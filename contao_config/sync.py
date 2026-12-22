"""
Automatic Contao configuration sync (SOP: Portal Configuration Migration and Parity).

The operator supplies the old and new portal URLs and a login. The agent finds both Contao backends, signs in, reads both
configurations in SOP order, and then
  * APPLIES what the SOP defines unambiguously (root URL suffix, social/utility/footer page lists copied from the old
    portal by page title, the hero section) through the supervised runner (verify by read-back, rollback on mismatch);
  * REPORTS everything it cannot or must not decide alone (missing pages/modules, count differences, language, news,
    applications, urgent messages, translations, roles) as items that need a human.
A record is only ever changed when it is found unambiguously; zero or several candidates is a review item, never a guess.
Roles, publication/access fields and deletions are impossible (see manifest.FORBIDDEN_FIELDS).
"""

import asyncio
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from playwright.async_api import async_playwright

from contao_config.driver import BackendDriver, ContaoError, normalize
from contao_config.manifest import RecordRef, validate_manifest
from contao_config.runner import CONFIG_RUNS_DIR, ConfigRunner
from core.foreground import install_banner
from core.progress import ProgressReporter

MODES = ("PLAN", "APPLY_AUTO", "APPLY_ASK")
SKIP_NAV = {"page", "themes", "article", "user", "group", "log", "files", "maintenance", "settings", "preview", "undo",
            "tpl_editor", "form", "login", "member", "mgroup", "debug", "backup", "repository_manager"}
GOOD = {"APPLIED", "ALREADY_OK"}
HUMAN = {"REVIEW", "MANUAL"}
PROBLEM = {"BLOCKED", "FAILED", "SKIPPED", "INTERRUPTED"}

MANUAL_STEPS = [
    ("hero-asset", "6.1", "Hero image asset and CSS class",
     "Upload the approved hero image to the public uploads folder and select it in the header-image content element. "
     "The hero CSS class must be confirmed with the configuration owner first (SOP 6.1/16.1)."),
    ("news-modules", "7", "News list and News Reader modules on their pages",
     "Add the matching news-list modules and the News Reader module to each page's article, choose the supported template and test list -> detail (SOP 7)."),
    ("applications", "9", "Internal / external application modules",
     "Inspect the Application modules (usually migrated automatically). Check Internal vs External type and the approved external destinations (SOP 9)."),
    ("urgent-messages", "11", "Urgent messages: remove obsolete HTML/CSS",
     "Remove the legacy HTML fragment and old CSS from the message elements only; never delete the messages themselves (SOP 11)."),
    ("translations", "12", "Translations and headings",
     "Import the approved translation package per language; do not machine-translate business/legal content (SOP 12)."),
    ("role-sync", "13", "Role synchronisation (MUM owner)",
     "Ask the MUM owner to confirm and run the approved role sync. The agent never creates, changes or deletes roles (SOP 13)."),
]


@dataclass
class SyncSettings:
    mode: str = "APPLY_AUTO"
    headless: bool = False
    slow_mo_ms: int = 250
    manual_login_seconds: int = 180
    ignore_tls_errors: bool = False
    old_backend_url: Optional[str] = None
    new_backend_url: Optional[str] = None

    def __post_init__(self):
        self.mode = (self.mode or "").upper()
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        self.slow_mo_ms = max(0, min(int(self.slow_mo_ms), 2000))


def clean_label(label: str) -> str:
    """Drops the trailing [alias] / (type) Contao appends to list rows."""
    return re.sub(r"\s*[\[(][^\])]*[\])]\s*$", "", (label or "").strip()).strip()


def _key(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", clean_label(label).lower())


def diff_lists(old: List[Dict[str, Any]], new: List[Dict[str, Any]]) -> Dict[str, Any]:
    old_keys, new_keys = [_key(r["label"]) for r in old], [_key(r["label"]) for r in new]
    show = {}
    for r in old + new:
        show.setdefault(_key(r["label"]), clean_label(r["label"]))
    ol, nl = set(old_keys), set(new_keys)
    dup = {k for keys in (old_keys, new_keys) for k in keys if k and keys.count(k) > 1}
    return {
        "old_count": len(old), "new_count": len(new),
        "matched": sorted(show[k] for k in ol & nl if k),
        "missing_in_new": sorted(show[k] for k in ol - nl if k),
        "extra_in_new": sorted(show[k] for k in nl - ol if k),
        "ambiguous": sorted(show[k] for k in dup),
    }


def _sop_key(sop: str) -> Tuple[int, ...]:
    return tuple(int(x) for x in sop.split("."))


def market_code(url: str) -> Optional[str]:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    m = re.match(r"^([a-z0-9_-]+)\.portal\.[a-z0-9.-]+$", host)
    if m and m.group(1) not in ("portal", "www"):
        return m.group(1).lower()
    parts = [p for p in parsed.path.split("/") if p]
    return parts[0].lower() if parts else None


def _ids(value: str) -> List[str]:
    return [p.strip() for p in (value or "").split(",") if p.strip()]


class ConfigSync:
    def __init__(
        self, old_portal_url: str, new_portal_url: str, username: str, password: str,
        settings: Optional[SyncSettings] = None, reporter: Optional[ProgressReporter] = None, run_id: Optional[str] = None,
        runs_dir: Path = CONFIG_RUNS_DIR, driver_factory: Optional[Callable[[str, str], Awaitable[Any]]] = None,
    ):
        self.settings = settings or SyncSettings()
        self.old_portal_url, self.new_portal_url = old_portal_url, new_portal_url
        self._username, self._password = username, password   # never logged or stored
        self.reporter = reporter or ProgressReporter()
        self.run_id = run_id or "cfg-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        self.runs_dir, self.run_path = runs_dir, runs_dir / self.run_id
        self.driver_factory = driver_factory
        self.market = market_code(new_portal_url) or market_code(old_portal_url) or "portal"
        self.items: List[Dict[str, Any]] = []
        self.runner: Optional[ConfigRunner] = None
        self.verdict = "NOT STARTED"
        self.old_backend = self.new_backend = ""
        self._old: Any = None
        self._new: Any = None
        self._evidence: Dict[str, Dict[str, str]] = {}
        self._changes: List[Dict[str, Any]] = []
        self._decide_early_all = False

    # ------------------------------------------------------------------ live state
    @property
    def mode(self) -> str:
        return self.settings.mode

    def _merged(self) -> List[Dict[str, Any]]:
        steps = self.runner.steps_public()["steps"] if self.runner else []
        allitems = self.items + steps
        return sorted(allitems, key=lambda i: _sop_key(i["sop"]))

    def state(self) -> Dict[str, Any]:
        r = self.runner
        return {
            "run_id": self.run_id, "mode": self.mode, "verdict": self.verdict, "phase": self.reporter.phase_name,
            "pending_approval": r.pending_approval if r else None, "approve_all": bool(r and r._approve_all),
            "items": self._merged(), "old_backend_url": self.old_backend, "new_backend_url": self.new_backend,
        }

    def decide(self, step_id: str, decision: str) -> bool:
        return bool(self.runner and self.runner.decide(step_id, decision))

    def approve_all_remaining(self):
        if self.runner:
            self.runner.approve_all_remaining()

    # ------------------------------------------------------------------ helpers
    def _log(self, message: str, level: str = "info"):
        self.reporter.log(message, level)

    def _item(self, item_id: str, sop: str, title: str, status: str, message: str = "", **extra) -> Dict[str, Any]:
        item = {
            "id": item_id, "sop": sop, "title": title, "kind": extra.pop("kind", "check"), "status": status, "message": message,
            "instructions": extra.pop("instructions", ""), "target": extra.pop("target", ""), "source": extra.pop("source", ""),
            "fields": [], "compare": [], "evidence": dict(self._evidence.get(item_id, {})), "depends_on": [], "details": extra,
        }
        self.items.append(item)
        self._log(f"[{sop}] {title}: {status}" + (f" - {message}" if message else ""),
                  "warn" if status in HUMAN | PROBLEM else "info")
        return item

    async def _shot(self, drv, item_id: str, tag: str):
        folder = self.run_path / "evidence"
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{item_id}_{tag}.jpg"
        try:
            await drv.screenshot(str(folder / name))
            self._evidence.setdefault(item_id, {})[tag] = name
        except Exception:
            pass

    async def _announce(self, drv, text: str):
        if not self.settings.headless and getattr(drv, "page", None) is not None:
            from core.foreground import announce
            await announce(drv.page, text)

    # ------------------------------------------------------------------ run
    async def run_full_comparison(self) -> Dict[str, Any]:  # entry point used by the shared job manager
        return await self.run()

    async def run(self) -> Dict[str, Any]:
        started = time.time()
        self.reporter.phase("Connecting", 3)
        try:
            if self.driver_factory:
                await self._execute(None)
            else:
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch(headless=self.settings.headless, slow_mo=self.settings.slow_mo_ms)
                    try:
                        await self._execute(browser)
                    finally:
                        await browser.close()
        except ContaoError as e:
            self.verdict = f"STOPPED - {e}"
            self._log(str(e), "error")
        return self._finish(started)

    async def _open(self, browser, label: str, color: str, portal_url: str, override: Optional[str]):
        if self.driver_factory:
            drv = await self.driver_factory(label, portal_url)
        else:
            ctx = await browser.new_context(viewport={"width": 1400, "height": 900}, ignore_https_errors=self.settings.ignore_tls_errors)
            if not self.settings.headless:
                await install_banner(ctx, label, color)
            drv = BackendDriver(await ctx.new_page(), "")
        base = (override or await drv.detect_backend(portal_url)).rstrip("/")
        drv.base_url = base
        self._log(f"[{label}] Contao backend: {base}")
        how = await drv.login(self._username, self._password, self.settings.manual_login_seconds,
                              log=lambda m: self._log(f"[{label}] {m}", "warn"))
        self._log(f"[{label}] signed in ({how})")
        return drv, base

    async def _execute(self, browser):
        s = self.settings
        self._log(f"Mode {s.mode} | market {self.market} | old {self.old_portal_url} | new {self.new_portal_url}")
        self._new, self.new_backend = await self._open(browser, "NEW portal (target)", "#c2185b", self.new_portal_url, s.new_backend_url)
        self._old, self.old_backend = await self._open(browser, "OLD portal (read-only source)", "#546e7a", self.old_portal_url, s.old_backend_url)
        self.reporter.phase("Reading both configurations (SOP order)", 10)
        await self._discover()
        self.reporter.check_cancelled()
        await self._apply_changes()

    # ------------------------------------------------------------------ discovery
    async def _guard(self, item_id: str, sop: str, title: str, coro):
        """One failing area must not stop the others: it becomes a BLOCKED item."""
        try:
            await coro
        except ContaoError as e:
            self._item(item_id, sop, title, "BLOCKED", str(e))
        except Exception as e:   # a Playwright timeout etc. in one area must not abort the others
            self._item(item_id, sop, title, "BLOCKED", f"Unexpected error: {type(e).__name__}: {str(e)[:200]}")

    async def _discover(self):
        self.reporter.check_cancelled()
        self.old_pages = self.new_pages = []
        await self._guard("page-tree", "3", "Page tree: old vs new", self._page_tree())
        self.reporter.phase("Backend data collections (SOP 3)", 18)
        await self._guard("data-collections", "3", "Data collections (urgent messages, external applications...)", self._collections())
        self.reporter.phase("Frontend modules (SOP 5-9)", 26)
        self.mods_old: List[Dict[str, Any]] = []
        self.mods_new: List[Dict[str, Any]] = []
        await self._guard("frontend-modules", "5", "Frontend modules: old vs new", self._modules())
        self.reporter.phase("Root page (SOP 4)", 32)
        await self._guard("root-page", "4.1", "Root page: URL suffix and language", self._root_page())
        self.reporter.phase("Header and footer page lists (SOP 5, 8)", 38)
        for pid, sop, title, rule in self._picker_defs():
            self.reporter.check_cancelled()
            await self._guard(pid, sop, title, self._picker(pid, sop, title, rule))
        self.reporter.phase("Hero section (SOP 6)", 44)
        await self._guard("hero-section", "6.1", "Homepage hero: article display section", self._hero())
        for mid, sop, title, text in MANUAL_STEPS:
            self._item(mid, sop, title, "MANUAL", "Human step - the agent never executes this", instructions=text, kind="manual")

    async def _page_tree(self):
        await self._announce(self._old, "Reading the page tree")
        self.old_pages = await self._old.list_records("page", None, None, expand=True)
        await self._shot(self._old, "page-tree", "old")
        await self._announce(self._new, "Reading the page tree")
        self.new_pages = await self._new.list_records("page", None, None, expand=True)
        await self._shot(self._new, "page-tree", "new")
        d = diff_lists(self.old_pages, self.new_pages)
        if d["missing_in_new"]:
            self._item("page-tree", "3", "Page tree: old vs new", "REVIEW",
                       f"{len(d['missing_in_new'])} page(s) of the old portal are not in the new portal "
                       "(intentionally retired pages need owner approval; the agent never creates pages).", **d)
        else:
            self._item("page-tree", "3", "Page tree: old vs new", "ALREADY_OK",
                       f"All {d['old_count']} old pages exist in the new portal ({len(d['extra_in_new'])} new-only).", **d)

    async def _collections(self):
        nav_old, nav_new = await self._old.list_nav(), await self._new.list_nav()
        new_do = {n["do"] for n in nav_new}
        rows, missing_modules = [], []
        for n in nav_old:
            self.reporter.check_cancelled()
            if n["do"] in SKIP_NAV:
                continue
            if n["do"] not in new_do:
                missing_modules.append(n["label"])
                continue
            if len(rows) >= 12:
                break
            try:
                o = len(await self._old.list_records(n["do"], None, None))
                c = len(await self._new.list_records(n["do"], None, None))
            except ContaoError as e:
                rows.append({"module": n["label"], "old": "?", "new": "?", "status": "BLOCKED", "note": str(e)[:80]})
                continue
            rows.append({"module": n["label"], "old": o, "new": c, "status": "ALREADY_OK" if o == c else "REVIEW",
                         "note": "" if o == c else "record counts differ"})
        bad = [r for r in rows if r["status"] != "ALREADY_OK"]
        status = "REVIEW" if bad or missing_modules else "ALREADY_OK"
        msg = (f"{len(rows)} collection(s) compared (editable rows on the first list view); "
               f"{len(bad)} differ, {len(missing_modules)} backend module(s) missing in the new portal.")
        self._item("data-collections", "3", "Data collections (urgent messages, external applications...)", status, msg,
                   rows=rows, missing_modules=missing_modules)

    async def _list_modules(self, drv) -> List[Dict[str, Any]]:
        mods: List[Dict[str, Any]] = []
        for theme in (await drv.list_records("themes", None, None))[:6]:
            for rec in await drv.list_records("themes", "tl_module", theme["id"]):
                mods.append({"id": rec["id"], "label": clean_label(rec["label"]), "theme": theme["id"]})
        return mods

    async def _modules(self):
        self.mods_old, self.mods_new = await self._list_modules(self._old), await self._list_modules(self._new)
        d = diff_lists(self.mods_old, self.mods_new)
        status = "REVIEW" if d["missing_in_new"] else "ALREADY_OK"
        self._item("frontend-modules", "5", "Frontend modules: old vs new", status,
                   (f"{len(d['missing_in_new'])} module(s) exist in the old portal but not in the new one." if d["missing_in_new"]
                    else f"All {d['old_count']} old modules exist in the new portal."), **d)

    # ---- root page ---------------------------------------------------------------------
    async def _find_roots(self, drv, pages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        roots = []
        for rec in pages[:15]:
            try:
                await drv.open_record(RecordRef(do="page", id=rec["id"]))
                t = await drv.read_field("type")
            except ContaoError:
                continue
            if t.get("found") and normalize(t.get("value")) == "root":
                roots.append(rec)
        return roots

    def _pick_root(self, roots: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if len(roots) == 1:
            return roots[0]
        hits = [r for r in roots if self.market and self.market in _key(r["label"])]
        return hits[0] if len(hits) == 1 else None

    async def _root_page(self):
        roots_old, roots_new = await self._find_roots(self._old, self.old_pages), await self._find_roots(self._new, self.new_pages)
        root_old, root_new = self._pick_root(roots_old), self._pick_root(roots_new)
        if not root_new:
            self._item("root-page", "4.1", "Root page: URL suffix and language", "REVIEW",
                       f"Could not identify the market root page in the new portal ({len(roots_new)} root page(s) found, market '{self.market}').")
            return
        ref = RecordRef(do="page", id=root_new["id"], label=clean_label(root_new["label"]))
        await self._new.open_record(ref)
        await self._shot(self._new, "root-suffix", "new")
        info = await self._new.read_field("urlSuffix")
        lang_new = await self._new.read_field("language")
        if not info.get("found"):
            self._item("root-suffix", "4.1", "Root page: URL suffix .html", "REVIEW",
                       "The 'urlSuffix' control was not found on the root page form (this Contao version may set it elsewhere).")
        elif normalize(info["value"]) == ".html":
            self._item("root-suffix", "4.1", "Root page: URL suffix .html", "ALREADY_OK", "URL suffix is already .html", target=self._ref(ref))
        else:
            self._changes.append({"id": "root-suffix", "sop": "4.1", "title": "Root page: set URL suffix to .html", "target": ref,
                                  "fields": {"urlSuffix": ".html"}})
        if root_old:
            await self._old.open_record(RecordRef(do="page", id=root_old["id"]))
            await self._shot(self._old, "root-language", "old")
            lang_old = await self._old.read_field("language")
            if lang_old.get("found") and lang_new.get("found"):
                same = normalize(lang_old["value"]) == normalize(lang_new["value"])
                self._item("root-language", "4.1", "Root page: language matches the old portal", "ALREADY_OK" if same else "REVIEW",
                           f"old '{normalize(lang_old['value'])}' / new '{normalize(lang_new['value'])}'"
                           + ("" if same else " - change only against an approved locale mapping (SOP 4.1)"),
                           compare=[{"old": normalize(lang_old["value"]), "new": normalize(lang_new["value"])}])
        else:
            self._item("root-language", "4.1", "Root page: language matches the old portal", "REVIEW",
                       "The old market root page could not be identified, so the language was not compared.")

    @staticmethod
    def _ref(ref: RecordRef) -> str:
        return f"{ref.do}{'/' + ref.table if ref.table else ''} #{ref.id}" + (f" ({ref.label})" if ref.label else "")

    # ---- header / footer page pickers ------------------------------------------------------
    def _picker_defs(self):
        def has(*words):
            return lambda n: all(w in n for w in words)

        def col(num):
            return lambda n: "footer" in n and bool(re.search(rf"(column|col){num}(?!\d)", n))

        defs = [("social-icons", "5.1", "Header social icons: pages and order", has("social", "icon")),
                ("utility-icons", "5.2", "Header utility icons: pages", has("utility", "icon"))]
        defs += [(f"footer-col-{n}", "8", f"Footer column {n}: pages and order", col(n)) for n in range(1, 5)]
        return defs

    async def _picker(self, item_id: str, sop: str, title: str, rule):
        old_m = [m for m in self.mods_old if rule(_key(m["label"]))]
        new_m = [m for m in self.mods_new if rule(_key(m["label"]))]
        if len(old_m) != 1 or len(new_m) != 1:
            self._item(item_id, sop, title, "REVIEW",
                       f"Expected exactly one matching module in each portal, found {len(old_m)} in old and {len(new_m)} in new "
                       "(the agent never picks a similar-looking module).",
                       old_candidates=[m["label"] for m in old_m], new_candidates=[m["label"] for m in new_m])
            return
        old_ref = RecordRef(do="themes", table="tl_module", id=old_m[0]["id"], label=old_m[0]["label"])
        new_ref = RecordRef(do="themes", table="tl_module", id=new_m[0]["id"], label=new_m[0]["label"])
        await self._announce(self._old, f"Reading {title}")
        await self._old.open_record(old_ref)
        await self._shot(self._old, item_id, "old")
        old_pages_f, old_order = await self._old.read_field("pages"), await self._old.read_field("orderPages")
        await self._announce(self._new, f"Reading {title}")
        await self._new.open_record(new_ref)
        await self._shot(self._new, item_id, "new")
        new_pages_f, new_order = await self._new.read_field("pages"), await self._new.read_field("orderPages")
        if not old_pages_f.get("found") or not new_pages_f.get("found"):
            self._item(item_id, sop, title, "REVIEW", "The 'pages' control was not found on the module form.",
                       target=self._ref(new_ref), source=self._ref(old_ref))
            return
        old_value = normalize(old_order["value"]) if old_order.get("found") and normalize(old_order["value"]) else normalize(old_pages_f["value"])
        current = normalize(new_pages_f["value"])
        if re.match(r"^[aOs]:\d+", old_value) or re.match(r"^[aOs]:\d+", current):
            self._item(item_id, sop, title, "REVIEW", "The page list is stored in a serialized format the agent does not edit.",
                       target=self._ref(new_ref), source=self._ref(old_ref))
            return
        old_ids = _ids(old_value)
        if not old_ids:
            self._item(item_id, sop, title, "REVIEW", "The old module has no pages selected - nothing to copy.",
                       target=self._ref(new_ref), source=self._ref(old_ref))
            return
        old_title = {str(p["id"]): clean_label(p["label"]) for p in self.old_pages}
        new_by_key: Dict[str, List[str]] = {}
        for p in self.new_pages:
            new_by_key.setdefault(_key(p["label"]), []).append(str(p["id"]))
        unknown = [i for i in old_ids if i not in old_title]
        unmapped = [old_title[i] for i in old_ids if i in old_title and len(new_by_key.get(_key(old_title[i]), [])) != 1]
        if unknown or unmapped:
            self._item(item_id, sop, title, "REVIEW",
                       "Not every old page maps to exactly one new page by title, so nothing was changed. "
                       f"Unmapped or ambiguous: {', '.join(unmapped + ['id ' + u for u in unknown])}",
                       target=self._ref(new_ref), source=self._ref(old_ref), unmapped=unmapped)
            return
        desired = ",".join(new_by_key[_key(old_title[i])][0] for i in old_ids)
        if _ids(current) == _ids(desired):
            self._item(item_id, sop, title, "ALREADY_OK", "Page list and order already match the old portal.",
                       target=self._ref(new_ref), source=self._ref(old_ref))
            return
        fields = {"pages": self._picker_value(new_pages_f, desired)}
        if new_order.get("found"):
            fields["orderPages"] = self._picker_value(new_order, desired)
        titles = [old_title[i] for i in old_ids]
        self._changes.append({"id": item_id, "sop": sop, "title": f"{title} ({', '.join(titles)[:90]})", "target": new_ref, "source": old_ref,
                              "fields": fields})

    @staticmethod
    def _picker_value(info: Dict[str, Any], value: str):
        return {"value": value, "widget": "hidden"} if info.get("type") == "hidden" else value

    # ---- hero --------------------------------------------------------------------------------
    async def _hero(self):
        articles = await self._new.list_records("article", None, None, expand=True)
        headers, hero, no_option = [], [], 0
        for rec in articles[:80]:
            self.reporter.check_cancelled()
            ref = RecordRef(do="article", table="tl_article", id=rec["id"], label=clean_label(rec["label"]))
            try:
                await self._new.open_record(ref)
                col = await self._new.read_field("inColumn")
            except ContaoError:
                continue
            if not col.get("found"):
                continue
            options = {o["value"] for o in col.get("options", [])}
            value = normalize(col["value"])
            if value == "header":
                if "hero_section" in options:
                    headers.append(ref)
                else:
                    no_option += 1
            elif value == "hero_section":
                hero.append(ref)
        if no_option and not headers:
            self._item("hero-section", "6.1", "Homepage hero: article display section", "REVIEW",
                       "The theme has no 'hero_section' layout section - verify the section key in the active theme first (SOP 6.1).")
        elif len(headers) == 1:
            ref = headers[0]
            await self._new.open_record(ref)
            await self._shot(self._new, "hero-section", "new")
            self._changes.append({"id": "hero-section", "sop": "6.1", "title": f"Move article '{ref.label}' from section header to hero_section",
                                  "target": ref, "fields": {"inColumn": "hero_section"}})
        elif len(headers) > 1:
            self._item("hero-section", "6.1", "Homepage hero: article display section", "REVIEW",
                       f"{len(headers)} articles are still in the legacy 'header' section; the agent will not guess which is the hero: "
                       + ", ".join(h.label for h in headers[:8]))
        elif hero:
            self._item("hero-section", "6.1", "Homepage hero: article display section", "ALREADY_OK",
                       f"{len(hero)} article(s) are already in hero_section.")
        else:
            self._item("hero-section", "6.1", "Homepage hero: article display section", "REVIEW",
                       "No article in the legacy 'header' or in 'hero_section' was found.")

    # ------------------------------------------------------------------ apply (supervised runner)
    async def _apply_changes(self):
        if not self._changes:
            self.verdict = "NO AUTOMATIC CHANGES NEEDED"
            return
        for ch in self._changes:
            ch["_ev"] = self._evidence.get(ch["id"], {})
        raw = {
            "market": self.market, "environment": "acceptance", "ticket": f"AUTO-{self.run_id}",
            "approver": self._username or "operator",
            "old_backend_url": self.old_backend, "new_backend_url": self.new_backend,
            "changes": [{"id": c["id"], "sop": c["sop"], "title": c["title"][:160],
                         "target": {"do": c["target"].do, "table": c["target"].table, "id": c["target"].id, "label": c["target"].label[:120]},
                         "fields": c["fields"]} for c in self._changes],
        }
        manifest, errors = validate_manifest(raw)
        if errors:
            for c in self._changes:
                self._item(c["id"], c["sop"], c["title"], "BLOCKED", "Plan rejected by the safety rules: " + "; ".join(errors)[:300])
            return
        mode = "PROPOSE" if self.settings.mode == "PLAN" else "APPLY_TEST"

        async def factory(label, _url):
            return self._new

        self.runner = ConfigRunner(manifest, mode, self._username, self._password, reporter=self.reporter, run_id=self.run_id,
                                   headless=self.settings.headless, slow_mo_ms=self.settings.slow_mo_ms,
                                   manual_login_seconds=self.settings.manual_login_seconds, runs_dir=self.runs_dir, driver_factory=factory)
        for ch in self._changes:
            step = self.runner.steps[ch["id"]]
            step["target"], step["source"] = self._ref(ch["target"]), self._ref(ch["source"]) if ch.get("source") else ""
            step["evidence"].update(ch["_ev"])
        if self.settings.mode == "APPLY_AUTO":
            self.runner.approve_all_remaining()
        await self.runner.run()

    # ------------------------------------------------------------------ report
    def _finish(self, started: float) -> Dict[str, Any]:
        if self.runner:
            self.verdict = self.runner.verdict
        items = self._merged()
        counts: Dict[str, int] = {}
        for i in items:
            counts[i["status"]] = counts.get(i["status"], 0) + 1
        human = sum(counts.get(s, 0) for s in HUMAN)
        if not self.runner and self.verdict in ("NOT STARTED", "NO AUTOMATIC CHANGES NEEDED"):
            self.verdict = f"NO AUTOMATIC CHANGES NEEDED - {human} item(s) need a human decision"
        elif human and not self.verdict.startswith("STOPPED"):
            self.verdict += f"; {human} item(s) need a human decision"
        tiles = {
            "applied": counts.get("APPLIED", 0), "planned": counts.get("PLANNED", 0), "already_ok": counts.get("ALREADY_OK", 0),
            "needs_human": human, "problems": sum(counts.get(s, 0) for s in PROBLEM),
        }
        report = {
            "run_id": self.run_id, "kind": "configuration", "mode": self.mode, "verdict": self.verdict,
            "generated_at": datetime.now().isoformat(timespec="seconds"), "duration_s": round(time.time() - started, 1),
            "market": self.market, "old_portal_url": self.old_portal_url, "new_portal_url": self.new_portal_url,
            "old_backend_url": self.old_backend, "new_backend_url": self.new_backend,
            "counts": counts, "tiles": tiles, "items": items,
            "log": [e["message"] for e in self.reporter.events if e["level"] in ("warn", "error", "phase")][-200:],
        }
        self.run_path.mkdir(parents=True, exist_ok=True)
        (self.run_path / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        self._log(f"Report saved: {self.run_path / 'report.json'}")
        return report

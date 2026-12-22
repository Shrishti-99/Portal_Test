"""
Automatic Contao configuration sync (SOP: Portal Configuration Migration and Parity).

The operator supplies the old and new portal URLs and a login. The agent finds both Contao backends, signs in and reads
both configurations section by section (pages, modules, articles, layouts...). For every matching record it compares every
form field and
  * APPLIES automatically the fields that exist on both forms with a different value and are safe to copy, plus the
    SOP-defined settings (root URL suffix, social/utility/footer page lists, hero section), through the supervised runner
    (stale-record check, save, read-back, side-effect check, rollback on mismatch);
  * ASKS the operator before changing sensitive fields (alias, language, jump-to page, templates...), renamed fields and
    fields that exist only on the NEW form (the operator can supply the value);
  * REPORTS what it must not or cannot decide alone (missing records, unmapped references, protected fields, form sections
    and buttons missing in the new form, manual SOP steps).
A record is only ever changed when found unambiguously; roles, publication/access fields and deletions are impossible.
"""

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from playwright.async_api import async_playwright

from contao_config.driver import BackendDriver, ContaoError, normalize
from contao_config.manifest import RecordRef, validate_manifest
from contao_config.runner import CONFIG_RUNS_DIR, ConfigRunner
from contao_config.sections import (DEFAULT_SECTIONS, SECTIONS, Section, clean_label, diff_forms, label_key as _key,
                                    match_records, norm_value)
from core.foreground import install_banner
from core.progress import ProgressReporter

MODES = ("PLAN", "APPLY_AUTO", "APPLY_ASK")
SKIP_NAV = {"page", "themes", "article", "user", "group", "log", "files", "maintenance", "settings", "preview", "undo",
            "tpl_editor", "form", "login", "member", "mgroup", "debug", "backup", "repository_manager"}
GOOD = {"APPLIED", "ALREADY_OK"}
HUMAN = {"REVIEW", "MANUAL"}
PROBLEM = {"BLOCKED", "FAILED", "SKIPPED", "INTERRUPTED"}
QUESTION_TIMEOUT_S = 1800
MAX_QUESTION_RECORDS = 50
MAX_DETAIL_ROWS = 200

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
    sections: List[str] = field(default_factory=lambda: list(DEFAULT_SECTIONS))
    max_records: int = 60        # records compared per section
    max_changes: int = 40        # automatic changes per run (blast-radius limit)

    def __post_init__(self):
        self.mode = (self.mode or "").upper()
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        self.slow_mo_ms = max(0, min(int(self.slow_mo_ms), 2000))
        unknown = [s for s in self.sections if s not in SECTIONS]
        if unknown:
            raise ValueError(f"unknown section(s): {', '.join(unknown)}")
        self.max_records = max(1, min(int(self.max_records), 300))
        self.max_changes = max(1, min(int(self.max_changes), 200))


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


def _slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit] or "x"


def _spec(plan: Dict[str, Any]):
    return {"value": plan["desired"], "widget": "hidden"} if plan.get("widget") == "hidden" else plan["desired"]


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
        self.versions: Dict[str, str] = {}
        self._old: Any = None
        self._new: Any = None
        self._evidence: Dict[str, Dict[str, str]] = {}
        self._changes: List[Dict[str, Any]] = []
        self._claim_ids: set = set()
        self._claim_names: Dict[str, set] = {"pages": {"urlSuffix"}, "articles": {"inColumn"}}
        self._ask_groups: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._new_groups: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._questions: List[Dict[str, Any]] = []
        self.pending_question: Optional[Dict[str, Any]] = None
        self._answers: Dict[str, Dict[str, Any]] = {}
        self._events: Dict[str, asyncio.Event] = {}
        self.old_pages: List[Dict[str, Any]] = []
        self.new_pages: List[Dict[str, Any]] = []
        self.mods_old: List[Dict[str, Any]] = []
        self.mods_new: List[Dict[str, Any]] = []
        self._stopped = False

    # ------------------------------------------------------------------ live state
    @property
    def mode(self) -> str:
        return self.settings.mode

    def _merged(self) -> List[Dict[str, Any]]:
        steps = self.runner.steps_public()["steps"] if self.runner else []
        return sorted(self.items + steps, key=lambda i: _sop_key(i["sop"]))

    def state(self) -> Dict[str, Any]:
        r = self.runner
        return {
            "run_id": self.run_id, "mode": self.mode, "verdict": self.verdict, "phase": self.reporter.phase_name,
            "pending_approval": r.pending_approval if r else None, "approve_all": bool(r and r._approve_all),
            "pending_question": self.pending_question, "versions": self.versions,
            "items": self._merged(), "old_backend_url": self.old_backend, "new_backend_url": self.new_backend,
        }

    def decide(self, step_id: str, decision: str) -> bool:
        return bool(self.runner and self.runner.decide(step_id, decision))

    def approve_all_remaining(self):
        if self.runner:
            self.runner.approve_all_remaining()

    def answer_question(self, qid: str, decision: str, value: Optional[str] = None) -> Optional[str]:
        """Operator's answer to the pending question. Returns an error text, or None when accepted."""
        q = self.pending_question
        if not q or q["id"] != qid:
            return "That question is not waiting for an answer"
        if decision == "skip":
            self._answers[qid] = {"decision": "skip"}
        elif decision == "apply":
            if q["kind"] == "new-field":
                value = "" if value is None else str(value)
                f = q["field"]
                if len(value) > 2000 or any(ord(c) < 32 and c not in "\n\t" for c in value):
                    return "The value is too long or contains control characters"
                if f["type"] == "select" and value not in {o["value"] for o in f["options"]}:
                    return "Choose one of the offered options"
                if f["type"] == "checkbox" and value not in ("", "1"):
                    return "A checkbox value must be on or off"
                if f["type"] != "checkbox" and not value.strip():
                    return "Enter a value, or choose Skip"
            self._answers[qid] = {"decision": "apply", "value": value}
        else:
            return "Unknown decision"
        self._events[qid].set()
        return None

    # ------------------------------------------------------------------ helpers
    def _log(self, message: str, level: str = "info"):
        self.reporter.log(message, level)

    def _item(self, item_id: str, sop: str, title: str, status: str, message: str = "", **extra) -> Dict[str, Any]:
        item = {
            "id": item_id, "sop": sop, "title": title, "kind": extra.pop("kind", "check"), "status": status, "message": message,
            "instructions": extra.pop("instructions", ""), "target": extra.pop("target", ""), "source": extra.pop("source", ""),
            "section": extra.pop("section", ""), "fields": [], "compare": [], "evidence": dict(self._evidence.get(item_id, {})),
            "depends_on": [], "details": extra,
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

    @staticmethod
    def _ref(ref: RecordRef) -> str:
        return f"{ref.do}{'/' + ref.table if ref.table else ''} #{ref.id}" + (f" ({ref.label})" if ref.label else "")

    def _claim(self, ref: RecordRef, *names: str):
        for n in names:
            self._claim_ids.add((ref.do, ref.table, ref.id, n))

    def _is_claimed(self, sec: Section, rec_id: int, name: str) -> bool:
        return (sec.do, sec.table, rec_id, name) in self._claim_ids or name in self._claim_names.get(sec.id, ())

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
        self._log(f"Mode {s.mode} | market {self.market} | sections {', '.join(s.sections)} | old {self.old_portal_url} | new {self.new_portal_url}")
        self._new, self.new_backend = await self._open(browser, "NEW portal (target)", "#c2185b", self.new_portal_url, s.new_backend_url)
        self._old, self.old_backend = await self._open(browser, "OLD portal (read-only source)", "#546e7a", self.old_portal_url, s.old_backend_url)
        await self._preflight()
        self.reporter.phase("Reading both configurations (SOP order)", 10)
        await self._discover()
        self.reporter.check_cancelled()
        await self._apply_changes()
        await self._ask_questions()

    async def _preflight(self):
        for side, drv in (("old", self._old), ("new", self._new)):
            reader = getattr(drv, "version", None)
            if reader:
                try:
                    self.versions[side] = await reader()
                except ContaoError:
                    self.versions[side] = ""
        if self.versions:
            self._log(f"Contao versions: old {self.versions.get('old') or 'unknown'}, new {self.versions.get('new') or 'unknown'}")

    # ------------------------------------------------------------------ discovery
    async def _guard(self, item_id: str, sop: str, title: str, coro, section: str = ""):
        """One failing area must not stop the others: it becomes a BLOCKED item."""
        try:
            await coro
        except ContaoError as e:
            self._item(item_id, sop, title, "BLOCKED", str(e), section=section)
        except Exception as e:   # a Playwright timeout etc. in one area must not abort the others
            self._item(item_id, sop, title, "BLOCKED", f"Unexpected error: {type(e).__name__}: {str(e)[:200]}", section=section)

    async def _discover(self):
        self.reporter.check_cancelled()
        await self._guard("page-tree", "3", "Page tree: old vs new", self._page_tree(), "pages")
        self.reporter.phase("Backend data collections (SOP 3)", 16)
        await self._guard("data-collections", "3", "Data collections (urgent messages, external applications...)", self._collections())
        self.reporter.phase("Frontend modules (SOP 5-9)", 22)
        await self._guard("frontend-modules", "5", "Frontend modules: old vs new", self._modules(), "modules")
        self.reporter.phase("Root page (SOP 4)", 26)
        await self._guard("root-page", "4.1", "Root page: URL suffix and language", self._root_page(), "pages")
        self.reporter.phase("Header and footer page lists (SOP 5, 8)", 30)
        for pid, sop, title, rule in self._picker_defs():
            self.reporter.check_cancelled()
            await self._guard(pid, sop, title, self._picker(pid, sop, title, rule), "modules")
        self.reporter.phase("Hero section (SOP 6)", 34)
        await self._guard("hero-section", "6.1", "Homepage hero: article display section", self._hero(), "articles")
        ctx = self._ref_ctx()
        span = 40.0 / max(1, len(self.settings.sections))
        for n, sec_id in enumerate(self.settings.sections):
            sec = SECTIONS[sec_id]
            self.reporter.phase(f"Comparing {sec.label}, field by field (SOP {sec.sop})", 36 + span * n)
            await self._guard(f"{sec.id}-summary", sec.sop, f"{sec.label}: field-by-field comparison", self._section(sec, ctx, 36 + span * n, span), sec.id)
        self._build_questions()
        for mid, sop, title, text in MANUAL_STEPS:
            self._item(mid, sop, title, "MANUAL", "Human step - the agent never executes this", instructions=text, kind="manual")

    def _ref_ctx(self) -> Dict[str, Any]:
        by_key: Dict[str, List[str]] = {}
        for p in self.new_pages:
            by_key.setdefault(_key(p["label"]), []).append(str(p["id"]))
        return {"old_titles": {str(p["id"]): clean_label(p["label"]) for p in self.old_pages}, "new_by_key": by_key}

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
                       "(intentionally retired pages need owner approval; the agent never creates pages).", section="pages", **d)
        else:
            self._item("page-tree", "3", "Page tree: old vs new", "ALREADY_OK",
                       f"All {d['old_count']} old pages exist in the new portal ({len(d['extra_in_new'])} new-only).", section="pages", **d)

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
                    else f"All {d['old_count']} old modules exist in the new portal."), section="modules", **d)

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
                       f"Could not identify the market root page in the new portal ({len(roots_new)} root page(s) found, market '{self.market}').",
                       section="pages")
            return
        ref = RecordRef(do="page", id=root_new["id"], label=clean_label(root_new["label"]))
        await self._new.open_record(ref)
        await self._shot(self._new, "root-suffix", "new")
        info = await self._new.read_field("urlSuffix")
        lang_new = await self._new.read_field("language")
        if not info.get("found"):
            self._item("root-suffix", "4.1", "Root page: URL suffix .html", "REVIEW",
                       "The 'urlSuffix' control was not found on the root page form (this Contao version may set it elsewhere).", section="pages")
        elif normalize(info["value"]) == ".html":
            self._item("root-suffix", "4.1", "Root page: URL suffix .html", "ALREADY_OK", "URL suffix is already .html",
                       target=self._ref(ref), section="pages")
        else:
            self._changes.append({"id": "root-suffix", "sop": "4.1", "title": "Root page: set URL suffix to .html", "target": ref,
                                  "fields": {"urlSuffix": ".html"}, "section": "pages"})
        if root_old:
            await self._old.open_record(RecordRef(do="page", id=root_old["id"]))
            await self._shot(self._old, "root-language", "old")
            lang_old = await self._old.read_field("language")
            if lang_old.get("found") and lang_new.get("found"):
                same = normalize(lang_old["value"]) == normalize(lang_new["value"])
                self._item("root-language", "4.1", "Root page: language matches the old portal", "ALREADY_OK" if same else "REVIEW",
                           f"old '{normalize(lang_old['value'])}' / new '{normalize(lang_new['value'])}'"
                           + ("" if same else " - change only against an approved locale mapping (SOP 4.1)"),
                           compare=[{"old": normalize(lang_old["value"]), "new": normalize(lang_new["value"])}], section="pages")
        else:
            self._item("root-language", "4.1", "Root page: language matches the old portal", "REVIEW",
                       "The old market root page could not be identified, so the language was not compared.", section="pages")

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
        for m in new_m:   # SOP-managed fields: the generic comparison must not touch them
            self._claim(RecordRef(do="themes", table="tl_module", id=m["id"]), "pages", "orderPages")
        if len(old_m) != 1 or len(new_m) != 1:
            self._item(item_id, sop, title, "REVIEW",
                       f"Expected exactly one matching module in each portal, found {len(old_m)} in old and {len(new_m)} in new "
                       "(the agent never picks a similar-looking module).", section="modules",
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
        common = dict(target=self._ref(new_ref), source=self._ref(old_ref), section="modules")
        if not old_pages_f.get("found") or not new_pages_f.get("found"):
            self._item(item_id, sop, title, "REVIEW", "The 'pages' control was not found on the module form.", **common)
            return
        old_value = normalize(old_order["value"]) if old_order.get("found") and normalize(old_order["value"]) else normalize(old_pages_f["value"])
        current = normalize(new_pages_f["value"])
        if re.match(r"^[aOs]:\d+", old_value) or re.match(r"^[aOs]:\d+", current):
            self._item(item_id, sop, title, "REVIEW", "The page list is stored in a serialized format the agent does not edit.", **common)
            return
        old_ids = _ids(old_value)
        if not old_ids:
            self._item(item_id, sop, title, "REVIEW", "The old module has no pages selected - nothing to copy.", **common)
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
                       f"Unmapped or ambiguous: {', '.join(unmapped + ['id ' + u for u in unknown])}", unmapped=unmapped, **common)
            return
        desired = ",".join(new_by_key[_key(old_title[i])][0] for i in old_ids)
        if _ids(current) == _ids(desired):
            self._item(item_id, sop, title, "ALREADY_OK", "Page list and order already match the old portal.", **common)
            return
        fields = {"pages": self._picker_value(new_pages_f, desired)}
        if new_order.get("found"):
            fields["orderPages"] = self._picker_value(new_order, desired)
        titles = [old_title[i] for i in old_ids]
        self._changes.append({"id": item_id, "sop": sop, "title": f"{title} ({', '.join(titles)[:90]})", "target": new_ref,
                              "source": old_ref, "fields": fields, "section": "modules"})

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
                       "The theme has no 'hero_section' layout section - verify the section key in the active theme first (SOP 6.1).", section="articles")
        elif len(headers) == 1:
            ref = headers[0]
            await self._new.open_record(ref)
            await self._shot(self._new, "hero-section", "new")
            self._changes.append({"id": "hero-section", "sop": "6.1", "title": f"Move article '{ref.label}' from section header to hero_section",
                                  "target": ref, "fields": {"inColumn": "hero_section"}, "section": "articles"})
        elif len(headers) > 1:
            self._item("hero-section", "6.1", "Homepage hero: article display section", "REVIEW",
                       f"{len(headers)} articles are still in the legacy 'header' section; the agent will not guess which is the hero: "
                       + ", ".join(h.label for h in headers[:8]), section="articles")
        elif hero:
            self._item("hero-section", "6.1", "Homepage hero: article display section", "ALREADY_OK",
                       f"{len(hero)} article(s) are already in hero_section.", section="articles")
        else:
            self._item("hero-section", "6.1", "Homepage hero: article display section", "REVIEW",
                       "No article in the legacy 'header' or in 'hero_section' was found.", section="articles")

    # ---- generic section comparison -------------------------------------------------------------
    async def _records(self, drv, sec: Section) -> List[Dict[str, Any]]:
        if sec.themed:
            out: List[Dict[str, Any]] = []
            for theme in (await drv.list_records("themes", None, None))[:6]:
                out += [{"id": r["id"], "label": r["label"]} for r in await drv.list_records("themes", sec.table, theme["id"])]
            return out
        return [{"id": r["id"], "label": r["label"]} for r in await drv.list_records(sec.do, None, None, expand=True)]

    @staticmethod
    def _sec_ref(sec: Section, rec: Dict[str, Any]) -> RecordRef:
        return RecordRef(do=sec.do, table=sec.table, id=rec["id"], label=clean_label(rec["label"])[:120])

    async def _section(self, sec: Section, ctx: Dict[str, Any], base_pct: float, span: float):
        item_id = f"{sec.id}-summary"
        title = f"{sec.label}: field-by-field comparison"
        old_recs = await self._records(self._old, sec)
        await self._shot(self._old, item_id, "old")
        new_recs = await self._records(self._new, sec)
        await self._shot(self._new, item_id, "new")
        m = match_records(old_recs, new_recs)
        pairs = m["pairs"][: self.settings.max_records]
        skipped_by_cap = len(m["pairs"]) - len(pairs)
        rows, unsafe_rows, protected_rows, form_rows = [], [], [], []
        totals = {"same": 0, "auto": 0, "ask": 0, "new": 0, "blocked": 0}
        for i, (o, n) in enumerate(pairs, 1):
            self.reporter.check_cancelled()
            self.reporter.advance(int(base_pct + span * i / max(1, len(pairs))))
            ref_o, ref_n = self._sec_ref(sec, o), self._sec_ref(sec, n)
            label = ref_n.label
            self._log(f"[{sec.sop}] {sec.label}: comparing '{label}' ({i}/{len(pairs)})")
            try:
                await self._announce(self._old, f"{sec.label}: {label} ({i}/{len(pairs)})")
                await self._old.open_record(ref_o)
                old_form = await self._old.read_form()
                await self._announce(self._new, f"{sec.label}: {label} ({i}/{len(pairs)})")
                await self._new.open_record(ref_n)
                new_form = await self._new.read_form()
            except ContaoError as e:
                totals["blocked"] += 1
                rows.append({"record": label, "status": "BLOCKED", "note": str(e)[:140]})
                continue
            d = diff_forms(old_form, new_form, ctx)
            d["auto"] = [p for p in d["auto"] if not self._is_claimed(sec, n["id"], p["name"])]
            d["ask"] = [p for p in d["ask"] if not self._is_claimed(sec, n["id"], p["name"])]
            d["new_fields"] = [f for f in d["new_fields"] if not self._is_claimed(sec, n["id"], f["name"])]
            totals["same"] += d["same"]
            totals["auto"] += len(d["auto"])
            totals["ask"] += len(d["ask"])
            totals["new"] += len(d["new_fields"])
            cid = f"{sec.id}-{n['id']}"
            if d["auto"]:
                await self._shot(self._old, cid, "old")
                await self._shot(self._new, cid, "new")
                self._changes.append({"id": cid, "sop": sec.sop, "title": f"{sec.label}: {label}", "target": ref_n, "source": ref_o,
                                      "fields": {p["name"]: _spec(p) for p in d["auto"]}, "section": sec.id})
            for p in d["ask"]:
                g = self._ask_groups.setdefault((sec.id, p["name"]), {"sec": sec, "plan": p, "records": []})
                g["records"].append({"ref": ref_n, "label": label, "current": p["new"], "before": p["before"], "proposed": p["desired"],
                                     "proposed_label": p.get("desired_label", p["desired"]), "widget": p.get("widget"), "origin": p.get("origin", "")})
            for f in d["new_fields"]:
                g = self._new_groups.setdefault((sec.id, f["name"]), {"sec": sec, "field": f, "records": []})
                g["records"].append({"ref": ref_n, "label": label, "current": f["current"], "before": f["before"]})
            for u in d["unsafe"]:
                unsafe_rows.append({"record": label, "field": u["label"], "reason": u["reason"], "old": u["old"][:80], "new": u["new"][:80]})
            for pr in d["protected"]:
                protected_rows.append({"record": label, "field": pr["label"], "old": pr["old"][:80], "new": pr["new"][:80]})
            if d["legends_missing"] or d["buttons_missing"]:
                form_rows.append({"record": label, "legends_missing": d["legends_missing"], "buttons_missing": d["buttons_missing"]})
            rows.append({"record": label, "status": "CHANGE" if d["auto"] else ("ASK" if d["ask"] or d["new_fields"] else ("REVIEW" if d["unsafe"] else "SAME")),
                         "auto": len(d["auto"]), "ask": len(d["ask"]), "new_fields": len(d["new_fields"]), "unsafe": len(d["unsafe"])})
        needs_human = bool(unsafe_rows or m["missing_in_new"] or m["ambiguous"] or totals["ask"] or totals["new"] or totals["blocked"]
                           or form_rows or skipped_by_cap)
        msg = (f"{len(pairs)} matching record(s) compared field by field ({totals['same']} identical field(s)): "
               f"{totals['auto']} auto-change(s), {totals['ask']} + {totals['new']} field(s) need your approval, "
               f"{len(unsafe_rows)} not copyable, {len(protected_rows)} protected, {len(m['missing_in_new'])} record(s) missing in the new portal.")
        if skipped_by_cap:
            msg += f" {skipped_by_cap} more record(s) were not compared (limit {self.settings.max_records} per section)."
        self._item(item_id, sec.sop, title, "REVIEW" if needs_human else "ALREADY_OK", msg, section=sec.id,
                   records=rows[:MAX_DETAIL_ROWS], unsafe=unsafe_rows[:MAX_DETAIL_ROWS], protected=protected_rows[:MAX_DETAIL_ROWS],
                   form_differences=form_rows[:MAX_DETAIL_ROWS], missing_in_new=m["missing_in_new"], extra_in_new=m["extra_in_new"],
                   ambiguous=m["ambiguous"], totals=totals)

    # ---- approval questions ------------------------------------------------------------------------
    def _build_questions(self):
        for (sec_id, name), g in self._ask_groups.items():
            sec, plan = g["sec"], g["plan"]
            origin = "renamed field (found by its label)" if plan.get("origin") == "renamed" else "sensitive field"
            self._add_question({
                "id": f"q-{sec_id}-{_slug(name)}", "kind": "approval", "sop": sec.sop, "section": sec_id,
                "title": f"{sec.label}: {origin} '{plan['label']}' differs from the old portal",
                "field": {"name": name, "label": plan["label"], "type": plan["type"], "options": []},
                "records": g["records"]})
        for (sec_id, name), g in self._new_groups.items():
            sec, f = g["sec"], g["field"]
            self._add_question({
                "id": f"q-{sec_id}-{_slug(name)}-new", "kind": "new-field", "sop": sec.sop, "section": sec_id,
                "title": f"{sec.label}: new field '{f['label']}' exists only in the new Contao",
                "field": {"name": name, "label": f["label"], "type": f["type"], "options": f["options"], "legend": f["legend"]},
                "records": g["records"]})

    def _add_question(self, q: Dict[str, Any]):
        total = len(q["records"])
        q["records"] = q["records"][:MAX_QUESTION_RECORDS]
        q["total"] = total
        self._questions.append(q)
        verb = "needs your approval" if q["kind"] == "approval" else "needs a value from you"
        plan_note = " Not asked in plan mode." if self.settings.mode == "PLAN" else ""
        self._item(q["id"], q["sop"], q["title"], "REVIEW", f"{total} record(s): {verb}.{plan_note}", kind="question",
                   section=q["section"], question=self._public_question(q))

    @staticmethod
    def _public_question(q: Dict[str, Any]) -> Dict[str, Any]:
        return {"id": q["id"], "kind": q["kind"], "sop": q["sop"], "title": q["title"], "field": q["field"], "total": q["total"],
                "rows": [{"record": r["label"], "current": r["current"], "proposed": r.get("proposed_label", r.get("proposed", ""))}
                         for r in q["records"]]}

    def _item_of(self, item_id: str) -> Dict[str, Any]:
        return next(i for i in self.items if i["id"] == item_id)

    async def _ask_questions(self):
        if not self._questions:
            return
        if self.settings.mode == "PLAN":
            return
        stopped = bool(self.runner and self.runner.verdict.startswith("STOPPED"))
        self.reporter.phase("Waiting for your approval (new and sensitive fields)", 85)
        for q in self._questions:
            item = self._item_of(q["id"])
            if stopped or self._stopped:
                item["status"], item["message"] = "BLOCKED", "Not asked: automation stopped after a failed change"
                continue
            answer = await self._wait_answer(q)
            if answer["decision"] != "apply":
                item["status"], item["message"] = "SKIPPED", "Skipped by the operator" if answer["decision"] == "skip" else "No answer in time"
                continue
            await self._apply_question(q, item, answer.get("value"))
            if item["status"] == "FAILED":
                self._stopped = True
        self.pending_question = None

    async def _wait_answer(self, q: Dict[str, Any]) -> Dict[str, Any]:
        self._events[q["id"]] = asyncio.Event()
        self.pending_question = self._public_question(q)
        self._item_of(q["id"])["message"] = "Waiting for your decision in the dashboard"
        self._log(f"Waiting for your decision: {q['title']}", "warn")
        waited = 0.0
        try:
            while not self._events[q["id"]].is_set():
                self.reporter.check_cancelled()
                try:
                    await asyncio.wait_for(self._events[q["id"]].wait(), 0.5)
                except asyncio.TimeoutError:
                    waited += 0.5
                    if waited > QUESTION_TIMEOUT_S:
                        return {"decision": "timeout"}
            return self._answers.get(q["id"], {"decision": "skip"})
        finally:
            self.pending_question = None

    async def _apply_question(self, q: Dict[str, Any], item: Dict[str, Any], value: Optional[str]):
        changes = []
        for i, r in enumerate(q["records"], 1):
            if q["kind"] == "new-field":
                desired, widget = ("" if value is None else str(value)), None
                if norm_value(r["before"]) == norm_value(desired):
                    continue
            else:
                desired, widget = r["proposed"], r.get("widget")
            spec = {"value": desired, "widget": "hidden"} if widget == "hidden" else desired
            changes.append({"id": f"{q['id']}-{i}"[:60], "sop": q["sop"], "title": f"{q['title']} - {r['label']}"[:160],
                            "target": r["ref"], "fields": {q["field"]["name"]: spec}, "section": q["section"], "_label": r["label"]})
        if not changes:
            item["status"], item["message"] = "ALREADY_OK", "Nothing to change: every record already has this value"
            return
        runner = self._make_runner(changes)
        if isinstance(runner, str):
            item["status"], item["message"] = "BLOCKED", runner
            return
        runner.approve_all_remaining()   # the operator just approved exactly these changes
        await runner.run()
        rows = []
        for c in changes:
            st = runner.steps[c["id"]]
            f = st["fields"][0] if st["fields"] else {}
            rows.append({"record": c["_label"], "before": f.get("before", ""), "after": f.get("desired", ""), "status": st["status"], "note": st["message"][:120]})
        item["details"]["results"] = rows
        applied = sum(1 for r in rows if r["status"] == "APPLIED")
        failed = [r for r in rows if r["status"] in ("FAILED", "BLOCKED")]
        first = next((runner.steps[c["id"]] for c in changes if runner.steps[c["id"]]["evidence"]), None)
        if first:
            item["evidence"].update(first["evidence"])
        item["status"] = "FAILED" if failed else ("APPLIED" if applied else "ALREADY_OK")
        item["message"] = f"Applied to {applied} of {len(rows)} record(s)" + (f"; {len(failed)} failed: {failed[0]['note']}" if failed else "")

    # ------------------------------------------------------------------ apply (supervised runner)
    def _manifest_for(self, changes: List[Dict[str, Any]]):
        raw = {
            "market": self.market, "environment": "acceptance", "ticket": f"AUTO-{self.run_id}",
            "approver": self._username or "operator",
            "old_backend_url": self.old_backend, "new_backend_url": self.new_backend,
            "changes": [{"id": c["id"], "sop": c["sop"], "title": c["title"][:160],
                         "target": {"do": c["target"].do, "table": c["target"].table, "id": c["target"].id, "label": c["target"].label[:120]},
                         "fields": c["fields"]} for c in changes],
        }
        return validate_manifest(raw)

    def _make_runner(self, changes: List[Dict[str, Any]]):
        manifest, errors = self._manifest_for(changes)
        if errors:
            return "Plan rejected by the safety rules: " + "; ".join(errors)[:300]
        mode = "PROPOSE" if self.settings.mode == "PLAN" else "APPLY_TEST"
        new_driver = self._new

        async def factory(label, _url):
            return new_driver

        return ConfigRunner(manifest, mode, self._username, self._password, reporter=self.reporter, run_id=self.run_id,
                            headless=self.settings.headless, slow_mo_ms=self.settings.slow_mo_ms,
                            manual_login_seconds=self.settings.manual_login_seconds, runs_dir=self.runs_dir, driver_factory=factory)

    async def _apply_changes(self):
        if not self._changes:
            self.verdict = "NO AUTOMATIC CHANGES NEEDED"
            return
        changes = sorted(self._changes, key=lambda c: (_sop_key(c["sop"]), c["id"]))
        cap = self.settings.max_changes
        for c in changes[cap:]:
            self._item(c["id"], c["sop"], c["title"], "REVIEW",
                       f"Change limit reached ({cap} automatic changes per run). Run again to continue; nothing was changed here.",
                       section=c.get("section", ""))
        changes = changes[:cap]
        runner = self._make_runner(changes)
        if isinstance(runner, str):
            for c in changes:
                self._item(c["id"], c["sop"], c["title"], "BLOCKED", runner, section=c.get("section", ""))
            return
        self.runner = runner
        for c in changes:
            step = runner.steps[c["id"]]
            step["target"], step["source"] = self._ref(c["target"]), self._ref(c["source"]) if c.get("source") else ""
            step["section"] = c.get("section", "")
            step["evidence"].update(self._evidence.get(c["id"], {}))
        if self.settings.mode == "APPLY_AUTO":
            runner.approve_all_remaining()
        await runner.run()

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
        applied_q = sum(1 for i in items if i["kind"] == "question" and i["status"] == "APPLIED")
        if applied_q:
            self.verdict += f"; {applied_q} approved field group(s) applied"
        tiles = {
            "applied": counts.get("APPLIED", 0), "planned": counts.get("PLANNED", 0), "already_ok": counts.get("ALREADY_OK", 0),
            "needs_human": human, "problems": sum(counts.get(s, 0) for s in PROBLEM),
        }
        report = {
            "run_id": self.run_id, "kind": "configuration", "mode": self.mode, "verdict": self.verdict,
            "generated_at": datetime.now().isoformat(timespec="seconds"), "duration_s": round(time.time() - started, 1),
            "market": self.market, "old_portal_url": self.old_portal_url, "new_portal_url": self.new_portal_url,
            "old_backend_url": self.old_backend, "new_backend_url": self.new_backend, "versions": self.versions,
            "sections": self.settings.sections, "counts": counts, "tiles": tiles, "items": items,
            "log": [e["message"] for e in self.reporter.events if e["level"] in ("warn", "error", "phase")][-200:],
        }
        self.run_path.mkdir(parents=True, exist_ok=True)
        (self.run_path / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        self._log(f"Report saved: {self.run_path / 'report.json'}")
        return report

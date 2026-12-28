"""
Enterprise QA Migration Validation Orchestrator
Coordinates authentication, discovery, mapping, catalog/document/deep-parity validation, readiness gating and reporting.

Key behaviours
- Foreground mode: two visible browser windows (OLD baseline / NEW candidate) with an on-page banner showing the current step.
- Old/New work that does not need both pages at once (login, crawl, catalog scrape) runs concurrently.
- False-positive controls: stable-page waits, retry-to-confirm for every finding, baseline-diffed console/network errors,
  direct probing of "unmapped" pages, catalog re-verification before declaring an app missing, ignore rules.
- Every run is saved under runs/<run_id>/ and compared with the previous run of the same portal pair.
"""

import asyncio
import difflib
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from playwright.async_api import async_playwright, Browser, BrowserContext, Page

from core.auth_manager import AuthManager
from core.accepted import load_accepted
from core.config import IgnoreRules, RunSettings, load_ignore_rules
from core.deep_parity import DeepParityEngine, catalog_order_findings
from core.discovery_engine import DiscoveryEngine
from core.document_validator import DocumentValidator
from core.error_monitor import ErrorCollector, split_regressions
from core.foreground import announce, install_banner
from core.mapping_engine import MappingEngine
from core.progress import ProgressReporter
from core.readiness_gate import ReadinessGate
from core.run_store import (RUNS_DIR, diff_runs, new_run_id, previous_problem_urls, previous_run, run_dir, save_run)
from core.stability import wait_for_stable
from core.ui_comparator import UIComparator
from reports.report_generator import ReportGenerator
from reports.triage import build_triage, covered_keys, is_accepted

BASE_DIR = Path(__file__).resolve().parent
SESSIONS_DIR = BASE_DIR / ".sessions"
VIEWPORT = {"width": 1366, "height": 850}
DEEP_PRIORITY = ("applications", "manual", "guide", "document", "publisher", "download")

UI_FEATURES = [
    ("has_search_box", "Header Search Bar & Input"),
    ("has_quick_jump_select", "Quick-Jump Target Page Dropdown"),
    ("has_recent_apps_drawer", "Recent Applications Drawer"),
    ("has_user_dropdown_logout", "User Menu / Logout"),
    ("has_breadcrumb", "Breadcrumb Navigation"),
]


def _norm_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


class PortalComparator:
    def __init__(
        self,
        old_portal_url: str,
        new_portal_url: str,
        username: str,
        password: str,
        languages: Optional[List[str]] = None,
        test_mode: str = "FULL",
        headless: Optional[bool] = None,
        settings: Optional[RunSettings] = None,
        reporter: Optional[ProgressReporter] = None,
        run_id: Optional[str] = None,
        runs_dir: Optional[Path] = None,
        ignore_rules: Optional[IgnoreRules] = None,
    ):
        self.old_portal_url = old_portal_url.rstrip("/") + "/"
        self.new_portal_url = new_portal_url.rstrip("/") + "/"
        self.username = username
        self.password = password
        self.settings = settings or RunSettings(
            test_mode=test_mode, headless=True if headless is None else headless, languages=languages or [])
        self.languages = self.settings.languages
        self.test_mode = self.settings.test_mode
        self.headless = self.settings.headless
        self.r = reporter or ProgressReporter(echo=True)
        self.run_id = run_id or new_run_id()
        self.runs_dir = runs_dir or RUNS_DIR
        self.ignore_rules = ignore_rules or load_ignore_rules()

        self.old_market = self._extract_market(self.old_portal_url)
        self.new_market = self._extract_market(self.new_portal_url)

        self.auth_manager = AuthManager(username, password, interactive=not self.settings.headless, log=self.r.log)
        self.mapping_engine = MappingEngine(self.old_market, self.new_market)
        self.ui_comparator = UIComparator()
        self.readiness_gate = ReadinessGate()
        self.report_generator = ReportGenerator()

    # ------------------------------------------------------------------ url helpers
    def _extract_market(self, url: str) -> Optional[str]:
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        sub_match = re.match(r'^([a-z0-9_-]+)\.portal\.mazdaeur\.com$', hostname)
        if sub_match and sub_match.group(1) not in ['portal', 'www']:
            return sub_match.group(1).lower()

        if 'portal.mazdaeur.com' in hostname:
            parts = [p for p in parsed.path.split('/') if p]
            if parts:
                return parts[0].lower()
        return None

    def _normalize_text(self, text: str) -> str:
        return _norm_text(text)

    def normalize_logical_url(self, url: str, is_old_portal: bool) -> str:
        if not url:
            return ""
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        path = parsed.path or "/"

        if "portal.mazdaeur.com" in hostname:
            market = self.old_market if is_old_portal else self.new_market
            if market:
                if path.startswith(f"/{market}/"):
                    path = path[len(market) + 1:]
                elif path == f"/{market}":
                    path = "/"
            return path.rstrip("/") or "/"

        return url.rstrip("/")

    def _to_new_url(self, old_url: str) -> str:
        return urljoin(self.new_portal_url, self.normalize_logical_url(old_url, True).lstrip("/"))

    # ------------------------------------------------------------------ browser setup
    def _session_path(self, url: str) -> Path:
        return SESSIONS_DIR / f"{(urlparse(url).hostname or 'portal')}.json"

    async def _new_context(self, browser: Browser, portal_url: str, label: str, color: str) -> BrowserContext:
        state = self._session_path(portal_url)
        context = await browser.new_context(
            viewport=VIEWPORT,
            ignore_https_errors=self.settings.ignore_tls_errors,
            storage_state=str(state) if self.settings.reuse_session and state.exists() else None,
        )
        if not self.settings.headless:
            await install_banner(context, label, color)
        return context

    async def _save_session(self, context: BrowserContext, portal_url: str):
        if not self.settings.reuse_session:
            return
        path = self._session_path(portal_url)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        await context.storage_state(path=str(path))
        os.chmod(path, 0o600)

    async def _launch(self, p, offset: int) -> Browser:
        args = [f"--window-size={VIEWPORT['width']},{VIEWPORT['height'] + 100}", f"--window-position={offset},{offset}"]
        if self.settings.ignore_tls_errors:
            args.append("--ignore-certificate-errors")
        return await p.chromium.launch(headless=self.settings.headless, slow_mo=self.settings.slow_mo_ms, args=args)

    # ------------------------------------------------------------------ catalog scraping
    async def _extract_applications_universal(self, page: Page, base_url: str, label: str) -> List[Dict[str, Any]]:
        apps_url = base_url.rstrip("/") + "/applications.html"
        for attempt in (1, 2):  # an empty result on the first try is usually a slow page, not an empty catalog
            try:
                await page.goto(apps_url, wait_until="domcontentloaded", timeout=45000)
                await wait_for_stable(page, 9000)
                apps = await self._scrape_applications(page, apps_url)
                if apps:
                    return apps
            except Exception as e:
                self.r.log(f"[{label}] catalog scrape attempt {attempt} failed: {str(e)[:100]}", "warn")
        return []

    async def _scrape_applications(self, page: Page, apps_url: str) -> List[Dict[str, Any]]:
        try:
            return await page.evaluate('''(pageUrl) => {
                const apps = [];
                const seen = new Set();
                const isVisible = e => !!(e && e.getClientRects().length) && getComputedStyle(e).opacity !== '0' && getComputedStyle(e).display !== 'none';

                // Strategy 1: Container based (Old Portal .ce_ctshoverbox / .isotope-item)
                document.querySelectorAll('.ce_ctshoverbox, .isotope-item, .application, .app-card, [class*="hoverbox"]').forEach(box => {
                    const h = box.querySelector('h1, h2, h3, h4, h5, strong, .headline');
                    const p = box.querySelector('p, .desc');
                    const a = box.querySelector('a[href*="http"], a[href*=".html"], a');
                    if (h && a && a.href && !a.href.endsWith('/applications.html')) {
                        const code = h.textContent.trim();
                        const desc = p ? p.textContent.trim() : '';
                        const title = desc && desc.length > code.length ? desc : code;
                        const acronym = desc && desc.length > code.length ? code : '';
                        const key = a.href.toLowerCase();
                        if (!seen.has(key)) {
                            seen.add(key);
                            apps.push({ title, acronym, direct_url: a.href, source_page: pageUrl, visible: isVisible(box) });
                        }
                    }
                });

                // Strategy 2: Link with heading inside (New Portal modern Bootstrap cards)
                document.querySelectorAll('main a').forEach(a => {
                    const h = a.querySelector('h1, h2, h3, h4, h5, strong, .headline');
                    const sub = a.querySelector('.badge, div, p, span');
                    if (h && a.href && !a.href.endsWith('/applications.html') &&
                        !a.href.includes('twitter.com') && !a.href.includes('instagram.com') &&
                        !a.href.includes('youtube.com') && !a.href.includes('linkedin.com')) {
                        const title = h.textContent.trim();
                        const acronym = sub ? sub.textContent.trim().split('\\n')[0] : '';
                        const key = a.href.toLowerCase();
                        if (!seen.has(key)) {
                            seen.add(key);
                            apps.push({ title, acronym, direct_url: a.href, source_page: pageUrl, visible: isVisible(a) });
                        }
                    }
                });

                return apps;
            }''', apps_url)
        except Exception:
            return []

    async def _audit_minute_ui_features(self, page: Page, base_url: str) -> Dict[str, Any]:
        try:
            await page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
            await wait_for_stable(page, 6000)
            ui_home = await page.evaluate('''() => ({
                has_search_box: !!document.querySelector('form.searchform, #topsearch, form[action*="search"]'),
                has_quick_jump_select: !!document.querySelector('select#target_page, select[name="target_page"], .quickjump select'),
                has_recent_apps_drawer: !!document.querySelector('[data-bs-target="#offcanvasRight"], .recent-applications, #recentApplications'),
                has_user_dropdown_logout: !!document.querySelector('.dropdown-toggle, a[href*="logout"]'),
                has_breadcrumb: !!document.querySelector('nav[aria-label="breadcrumb"], .breadcrumb, .mod_breadcrumb')
            })''')

            await page.goto(base_url.rstrip("/") + "/user-manuals.html", wait_until="domcontentloaded", timeout=30000)
            await wait_for_stable(page, 6000)
            ui_doc = await page.evaluate('''() => ({
                is_native_table: !!document.querySelector('table, .folder-nav'),
                is_iframe_filemanager: !!document.querySelector('iframe[src*="dialog.php"]'),
                has_live_filter: !!document.querySelector('input[type="search"], input[placeholder*="Filter"]')
            })''')
            ui_home["doc_management"] = ui_doc
            return ui_home
        except Exception as e:
            self.r.log(f"UI feature audit failed on {base_url}: {str(e)[:100]}", "warn")
            return {}

    # ------------------------------------------------------------------ catalog comparison
    def _catalog_item(self, key: str, title: str, status: str, badge_class: str, badge_text: str, verdict: str,
                      explanation: str, old_src: str, new_src: str, old_url: str, new_url: str,
                      impact: str, recommendation: str, prefix: str = "app") -> Dict[str, Any]:
        return {
            "id": f"{prefix}-{key}", "title": title, "category": "Applications Catalog", "status": status,
            "badge_class": badge_class, "badge_text": badge_text, "human_verdict": verdict, "explanation": explanation,
            "old_source_page": old_src, "new_source_page": new_src, "old_direct_url": old_url, "new_direct_url": new_url,
            "impact": impact, "recommendation": recommendation,
        }

    def _find_new_match(self, old_app: Dict[str, Any], new_apps: List[Dict[str, Any]], index: Dict[str, Dict[str, Any]],
                        taken: set) -> Optional[Dict[str, Any]]:
        t_norm, a_norm = _norm_text(old_app["title"]), _norm_text(old_app.get("acronym", ""))
        log_old = self.normalize_logical_url(old_app["direct_url"], True)
        for key in (t_norm, a_norm, log_old):
            if key and index.get(key):
                return index[key]
        # fuzzy fallback for small wording/punctuation changes
        best, best_ratio = None, 0.0
        for cand in new_apps:
            if id(cand) in taken:
                continue
            for a, b in ((t_norm, _norm_text(cand["title"])), (a_norm, _norm_text(cand.get("acronym", "")))):
                if len(a) >= 6 and len(b) >= 6:
                    ratio = difflib.SequenceMatcher(None, a, b).ratio()
                    if ratio > best_ratio:
                        best, best_ratio = cand, ratio
        return best if best_ratio >= 0.9 else None

    async def _reverify_missing(self, page_new: Page, missing: List[Dict[str, Any]]) -> set:
        """Second look before declaring apps missing: reload the New catalog, re-scrape and text-search it."""
        if not missing:
            return set()
        found = set()
        try:
            apps_url = self.new_portal_url + "applications.html"
            await page_new.goto(apps_url, wait_until="domcontentloaded", timeout=45000)
            await wait_for_stable(page_new, 9000)
            rescraped = await self._scrape_applications(page_new, apps_url)
            body = _norm_text(await page_new.evaluate("() => document.body ? document.body.innerText : ''"))
            keys = set()
            for a in rescraped:
                keys.update(k for k in (_norm_text(a["title"]), _norm_text(a.get("acronym", "")),
                                        self.normalize_logical_url(a["direct_url"], False)) if k)
            for app in missing:
                title = _norm_text(app["title"])
                log_old = self.normalize_logical_url(app["direct_url"], True)
                if (title and title in keys) or log_old in keys or (len(title) >= 6 and title in body):
                    found.add(app["direct_url"])
        except Exception as e:
            self.r.log(f"Could not re-verify missing applications: {str(e)[:100]}", "warn")
        return found

    async def _compare_catalog(self, apps_old, apps_new, page_new: Page) -> Dict[str, Any]:
        detailed, missing, mismatched, identical, additions = [], [], [], [], []
        matched_pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        matched_new_ids = set()
        old_src = self.old_portal_url + "applications.html"
        new_src = self.new_portal_url + "applications.html"

        index: Dict[str, Dict[str, Any]] = {}
        for a in apps_new:
            for key in (_norm_text(a["title"]), _norm_text(a.get("acronym", "")), self.normalize_logical_url(a["direct_url"], False)):
                if key and (key == _norm_text(a["title"]) or key == _norm_text(a.get("acronym", "")) or len(key) > 5):
                    index.setdefault(key, a)

        candidates_missing = []
        for old_app in apps_old:
            matched = self._find_new_match(old_app, apps_new, index, matched_new_ids)
            if matched:
                matched_pairs.append((old_app, matched))
                matched_new_ids.add(id(matched))
            else:
                candidates_missing.append(old_app)

        recovered = await self._reverify_missing(page_new, candidates_missing)

        for old_app, matched in matched_pairs:
            key = _norm_text(old_app["title"])
            log_old = self.normalize_logical_url(old_app["direct_url"], True)
            log_new = self.normalize_logical_url(matched["direct_url"], False)
            if log_old.lower() == log_new.lower():
                item = self._catalog_item(
                    key, old_app["title"], "PASS", "badge-pass", "Parity Match", "Exact Match: Verified Available and Identical",
                    f"'{old_app['title']}' is available on both portals and routes to identical endpoints.",
                    old_app["source_page"], matched["source_page"], old_app["direct_url"], matched["direct_url"],
                    "None. Users experience seamless SSO launch.", "No action needed.")
                identical.append(item)
            else:
                item = self._catalog_item(
                    key, old_app["title"], "MISMATCH", "badge-mismatch", "Target URL Differs", "Target Endpoint Divergence",
                    f"'{old_app['title']}' exists on both portals, but launches different destination URLs.",
                    old_app["source_page"], matched["source_page"], old_app["direct_url"], matched["direct_url"],
                    "Users land on different service endpoints.", "Confirm whether New Portal URL is intentional or requires correction.")
                mismatched.append(item)
            detailed.append(item)

        for old_app in candidates_missing:
            key = _norm_text(old_app["title"])
            if old_app["direct_url"] in recovered:
                item = self._catalog_item(
                    key, old_app["title"], "MISMATCH", "badge-mismatch", "Found, Different Structure", "Present on New Portal, but not as a matching catalog card",
                    f"'{old_app['title']}' was found on the New catalog page only on the second check / by text search, not as a matching card.",
                    old_app["source_page"], new_src, old_app["direct_url"], "FOUND (card structure differs)",
                    "Low: the application appears to exist, verify its card and link manually.", "Confirm the card renders with the expected title and link.")
                mismatched.append(item)
            else:
                item = self._catalog_item(
                    key, old_app["title"], "DEFECT_MISSING", "badge-missing", "Missing in New Portal", "CRITICAL REGRESSION: Application Missing in New Portal",
                    f"'{old_app['title']}' is accessible on Old Portal ({old_app['source_page']}), but is MISSING from New Portal catalog (confirmed on a second load).",
                    old_app["source_page"], f"{new_src} (NOT FOUND)", old_app["direct_url"], "NOT PRESENT",
                    "Users cannot find or launch this application on New Portal.",
                    f"Add '{old_app['title']}' card pointing to '{old_app['direct_url']}' in Contao catalog.")
                missing.append(item)
            detailed.append(item)

        for new_app in apps_new:
            if id(new_app) not in matched_new_ids:
                key = _norm_text(new_app["title"])
                item = self._catalog_item(
                    key, new_app["title"], "NEW_ADDITION", "badge-addition", "New Addition", "Allowed Enhancement: New Application Added",
                    f"'{new_app['title']}' was added in New Portal.", f"{old_src} (Not present)", new_app["source_page"],
                    "N/A (New Feature)", new_app["direct_url"], "Positive enhancement.", "Ensure user role provisioning.", prefix="app-new")
                additions.append(item)
                detailed.append(item)

        return {"detailed": detailed, "missing": missing, "mismatched": mismatched, "identical": identical,
                "additions": additions, "matched_pairs": matched_pairs}

    async def _aligned_catalog_order(self, deep: DeepParityEngine, page_old: Page, page_new: Page, apps_old, apps_new):
        """Returns (old_order, new_order, note). Both portals are put on the same alphabetical sort first; when that is not
        possible the order is only compared if both already use the same sort, otherwise it is reported as not tested."""
        apps_old_url, apps_new_url = self.old_portal_url + "applications.html", self.new_portal_url + "applications.html"
        sorts = []
        for page, url in ((page_old, apps_old_url), (page_new, apps_new_url)):
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                await wait_for_stable(page, 9000)
                sorts.append(await deep.apply_alphabetical_sort(page))
            except Exception:
                sorts.append(None)
        if all(sorts):
            deep.align_sort = True
            sorted_old = await self._scrape_applications(page_old, apps_old_url)
            sorted_new = await self._scrape_applications(page_new, apps_new_url)
            if sorted_old and sorted_new:
                note = (f"Both catalogs were switched to the same alphabetical sort before comparing order "
                        f"(Old default '{sorts[0]['before']}', New default '{sorts[1]['before']}').")
                return sorted_old, sorted_new, note
        defaults = [s["before"] for s in sorts if s]
        if len(defaults) == 2 and _norm_text(defaults[0]) == _norm_text(defaults[1]):
            return apps_old, apps_new, f"Both catalogs use the same default sort ('{defaults[0]}')."
        return None, None, ("Catalog order was NOT compared: the portals use different default sorts "
                            f"(Old: {sorts[0]['before'] if sorts[0] else 'no sort control found'}; "
                            f"New: {sorts[1]['before'] if sorts[1] else 'no sort control found'}) and could not be aligned.")

    @staticmethod
    def _match_pairs(order_old, order_new, previous_pairs):
        """Re-pairs matched applications against freshly scraped (re-sorted) lists by URL, falling back to the earlier titles."""
        new_by_url = {a["direct_url"]: a for a in order_new}
        new_by_title = {_norm_text(a["title"]): a for a in order_new}
        old_by_url = {a["direct_url"]: a for a in order_old}
        old_by_title = {_norm_text(a["title"]): a for a in order_old}
        pairs = []
        for o, n in previous_pairs:
            o2 = old_by_url.get(o["direct_url"]) or old_by_title.get(_norm_text(o["title"]))
            n2 = new_by_url.get(n["direct_url"]) or new_by_title.get(_norm_text(n["title"]))
            if o2 and n2:
                pairs.append((o2, n2))
        return pairs

    # ------------------------------------------------------------------ mapping verification
    async def _probe_unmapped(self, page_new: Page, mapped_pages: List[Dict[str, Any]]) -> int:
        """A page missing from the (size-limited) New crawl is not necessarily missing: probe its route directly."""
        recovered = 0
        for m in mapped_pages:
            if m["status"] != "MISSING_IN_NEW":
                continue
            candidate = urljoin(self.new_portal_url, m["logical_path"].lstrip("/"))
            try:
                resp = await page_new.request.get(candidate, timeout=20000, ignore_https_errors=self.settings.ignore_tls_errors)
                same_host = urlparse(resp.url).hostname == urlparse(self.new_portal_url).hostname
                if resp.status == 200 and same_host:
                    m.update({"new_url": candidate, "match_type": "DIRECT_PROBE", "confidence": "HIGH", "status": "MAPPED",
                              "review_required": False,
                              "evidence": f"Route '{m['logical_path']}' was not reached by the crawl but responds HTTP 200 on the New Portal."})
                    recovered += 1
            except Exception:
                continue
        return recovered

    async def _check_status_regressions(self, mapped_pages, disc_old, disc_new) -> List[Dict[str, Any]]:
        """New-portal pages that fail (>=400 / lost session) while their Old counterpart loads fine."""
        old_status = {p["url"]: p for p in disc_old["pages"]}
        new_status = {p["url"]: p for p in disc_new["pages"]}
        records = []
        for m in mapped_pages:
            if m["status"] != "MAPPED" or not m.get("new_url"):
                continue
            o, n = old_status.get(m["old_url"]), new_status.get(m["new_url"])
            if not o or not n or n["status"] < 400 or o["status"] >= 400:
                continue
            code = n["status"]
            blocking = code == 404 or code >= 500
            records.append({
                "portal": "new", "kind": "http", "type": f"HTTP {code} Page Error", "status_code": code, "resource_type": "document",
                "severity": "HIGH" if blocking else "MEDIUM", "resource_key": m["logical_path"], "message_key": "",
                "browser_page_url": m["new_url"], "failed_resource": m["new_url"], "blocking": blocking, "count": 1,
                "signature": f"page-status|{code}|{m['logical_path']}",
                "human_explanation": (f"{m['new_url']} failed on the New Portal ({n.get('error') or 'HTTP ' + str(code)}), "
                                      f"while the equivalent Old page {m['old_url']} loads correctly."),
                "reproduce_guide": f"Open {m['new_url']} in a browser.",
                "recommendation": f"Add or fix the page route '{m['logical_path']}' in the Contao page structure.",
            })
        return records

    async def _probe_known_paths(self, page_old: Page, page_new: Page, paths: List[str]) -> List[Dict[str, Any]]:
        records = []
        for path in paths:
            try:
                ro = await page_old.request.get(urljoin(self.old_portal_url, path.lstrip("/")), timeout=15000,
                                                ignore_https_errors=self.settings.ignore_tls_errors)
                rn = await page_new.request.get(urljoin(self.new_portal_url, path.lstrip("/")), timeout=15000,
                                                ignore_https_errors=self.settings.ignore_tls_errors)
            except Exception:
                continue
            if ro.status < 400 and rn.status >= 400:  # only a regression when the Old portal serves it
                url = urljoin(self.new_portal_url, path.lstrip("/"))
                blocking = rn.status == 404 or rn.status >= 500
                records.append({
                    "portal": "new", "kind": "http", "type": f"HTTP {rn.status} Page Error", "status_code": rn.status,
                    "resource_type": "document", "severity": "HIGH", "resource_key": path, "message_key": "",
                    "browser_page_url": url, "failed_resource": url, "blocking": blocking, "count": 1,
                    "signature": f"page-status|{rn.status}|{path}",
                    "human_explanation": f"{url} returns HTTP {rn.status} on the New Portal, but {path} works on the Old Portal.",
                    "reproduce_guide": f"Open {url} in a browser.",
                    "recommendation": f"Add missing page alias '{path}' in Contao page structure.",
                })
        return records

    # ------------------------------------------------------------------ UI discrepancies
    def _ui_discrepancies(self, ui_old: Dict[str, Any], ui_new: Dict[str, Any]) -> List[Dict[str, Any]]:
        out = []
        for key, name in UI_FEATURES:
            if key not in ui_old or key not in ui_new or ui_old[key] == ui_new[key]:
                continue
            removed = ui_old[key] and not ui_new[key]
            out.append({
                "feature": name,
                "old_status": "Present" if ui_old[key] else "Not present",
                "new_status": "Removed from New Portal" if removed else "Present (new)",
                "verdict": "UI Feature Removed" if removed else "New UX Control Added",
                "explanation": (f"{name} exists on the Old Portal but was not found on the New Portal." if removed
                                else f"{name} was added on the New Portal.")
            })
        doc_old, doc_new = ui_old.get("doc_management", {}), ui_new.get("doc_management", {})
        if doc_old and doc_new and doc_old.get("is_iframe_filemanager") != doc_new.get("is_iframe_filemanager"):
            out.append({
                "feature": "Document Manager Architecture",
                "old_status": "Legacy Iframe Filemanager (dialog.php)" if doc_old.get("is_iframe_filemanager") else "Native Table Module",
                "new_status": "Legacy Iframe Filemanager (dialog.php)" if doc_new.get("is_iframe_filemanager") else "Native Responsive Table Module",
                "verdict": "Architecture Changed",
                "explanation": "The document manager implementation differs between the portals."
            })
        return out

    # ------------------------------------------------------------------ main run
    async def run_full_comparison(self) -> Dict[str, Any]:
        """Executes enterprise end-to-end migration validation and persists the report."""
        report = await self._run()
        try:
            previous = previous_run(self.old_portal_url, self.new_portal_url, self.run_id, self.runs_dir)
            report["run_diff"] = diff_runs(report, previous)
            save_run(report, self.runs_dir)
            self.r.log(f"Report saved to {run_dir(self.run_id, self.runs_dir) / 'report.json'}")
        except Exception as e:
            self.r.log(f"Could not persist run: {str(e)[:120]}", "warn")
        return report

    async def _run(self) -> Dict[str, Any]:
        s, r = self.settings, self.r
        mode = s.test_mode
        evidence_dir = run_dir(self.run_id, self.runs_dir) / "evidence"

        r.phase("Launching browsers", 2)
        r.log(f"Mode: {mode} | {'headless' if s.headless else 'FOREGROUND (visible browser windows)'} | run {self.run_id}")

        async with async_playwright() as p:
            browser_old = await self._launch(p, 0)
            browser_new = await self._launch(p, 60)
            context_old = context_new = None
            try:
                context_old = await self._new_context(browser_old, self.old_portal_url, "OLD portal (baseline)", "#6c757d")
                context_new = await self._new_context(browser_new, self.new_portal_url, "NEW portal (candidate)", "#c8102e")
                page_old, page_new = await context_old.new_page(), await context_new.new_page()

                collector_old = ErrorCollector("old", self.old_portal_url, self.old_market, self.ignore_rules)
                collector_new = ErrorCollector("new", self.new_portal_url, self.new_market, self.ignore_rules)
                collector_old.attach(page_old)
                collector_new.attach(page_new)

                # PHASE 1: authenticate both portals concurrently
                r.phase("Authenticating", 5)
                await announce(page_old, "Signing in...", front=True)
                await announce(page_new, "Signing in...", front=True)
                auth_old, auth_new = await asyncio.gather(
                    self.auth_manager.authenticate(page_old, self.old_portal_url),
                    self.auth_manager.authenticate(page_new, self.new_portal_url))
                for label, auth in (("Old", auth_old), ("New", auth_new)):
                    r.log(f"{label} portal authentication: {'OK via ' + auth['auth_method'] if auth['authenticated'] else 'FAILED - ' + str(auth['error'])}",
                          "info" if auth["authenticated"] else "error")
                if not (auth_old["authenticated"] and auth_new["authenticated"]):
                    # Crawling a login page would only produce meaningless "missing everything" defects.
                    return await self._build(page_old, page_new, auth_old, auth_new, {}, collector_old, collector_new,
                                             aborted="Authentication failed; no portal content was compared.")
                if s.reuse_session:
                    await self._save_session(context_old, self.old_portal_url)
                    await self._save_session(context_new, self.new_portal_url)

                # PHASE 2: discovery
                r.phase("Discovering pages", 12)
                only_old, only_new = self._scope_paths(mode)
                counts = {"old": 0, "new": 0}

                def progress(side: str):
                    def cb(n: int, total: int, url: str):
                        counts[side] = n
                        r.advance(12 + int(28 * (counts["old"] + counts["new"]) / (2 * max(1, s.max_pages))))
                        r.log(f"[{side.upper()}] crawling {n}/{total}: {urlparse(url).path or '/'}")
                    return cb

                await announce(page_old, "Discovering pages (crawl)", front=True)
                await announce(page_new, "Discovering pages (crawl)", front=True)
                eng_old = DiscoveryEngine(self.old_portal_url, s.max_depth, s.max_pages, only_paths=only_old, on_page=progress("old"))
                eng_new = DiscoveryEngine(self.new_portal_url, s.max_depth, s.max_pages, only_paths=only_new, on_page=progress("new"))
                disc_old, disc_new = await asyncio.gather(eng_old.crawl(page_old), eng_new.crawl(page_new))
                r.log(f"Discovered {disc_old['total_pages_discovered']} Old / {disc_new['total_pages_discovered']} New pages.")

                # PHASE 3: mapping (+ direct probe of unmapped routes)
                r.phase("Mapping pages", 42)
                mapped_pages = self.mapping_engine.map_portals(disc_old["pages"], disc_new["pages"])
                recovered = await self._probe_unmapped(page_new, mapped_pages)
                if recovered:
                    r.log(f"{recovered} route(s) missing from the New crawl were verified by direct request (not defects).")

                # PHASE 4: application catalog + UI features (old/new concurrently)
                r.phase("Scraping application catalog", 47)
                await announce(page_old, "Reading application catalog", front=True)
                await announce(page_new, "Reading application catalog", front=True)
                apps_old, apps_new = await asyncio.gather(
                    self._extract_applications_universal(page_old, self.old_portal_url, "OLD"),
                    self._extract_applications_universal(page_new, self.new_portal_url, "NEW"))
                r.log(f"Catalog: {len(apps_old)} Old application(s), {len(apps_new)} New application(s).")
                await announce(page_old, "Auditing UI features")
                await announce(page_new, "Auditing UI features")
                ui_old, ui_new = await asyncio.gather(
                    self._audit_minute_ui_features(page_old, self.old_portal_url),
                    self._audit_minute_ui_features(page_new, self.new_portal_url))

                # PHASE 5: documents
                doc_diffs: List[Dict[str, Any]] = []
                doc_note: Optional[str] = None
                if mode in ("FULL", "INCREMENTAL", "TARGETED"):
                    r.phase("Validating documents", 54)
                    await announce(page_new, "Validating documents and downloads", front=True)
                    validator = DocumentValidator(page_new, s.ignore_tls_errors, page_old=page_old)
                    doc_diffs = await validator.compare_documents(disc_old["documents"], disc_new["documents"])
                    r.log(f"{len(doc_diffs)} document(s) compared.")
                    if not disc_old["documents"]:
                        doc_note = ("No downloadable documents were found by the crawler (the document library is loaded dynamically "
                                    "inside folders), so document availability and content were NOT TESTED.")
                        r.log(doc_note, "warn")

                # PHASE 6: catalog parity
                r.phase("Comparing catalog", 60)
                not_tested_notes: List[str] = [doc_note] if doc_note else []
                catalog = {"detailed": [], "missing": [], "mismatched": [], "identical": [], "additions": [], "matched_pairs": []}
                if not apps_old:
                    not_tested_notes.append("The Old portal's application catalog could not be read, so catalog parity was NOT TESTED.")
                elif not apps_new:
                    not_tested_notes.append("The New portal's application catalog could not be read (0 applications scraped), so catalog parity was NOT TESTED.")
                else:
                    catalog = await self._compare_catalog(apps_old, apps_new, page_new)

                # PHASE 7: deep element-level parity
                r.phase("Deep parity checks", 64)
                deep = DeepParityEngine(confirm=s.confirm_findings, evidence_dir=evidence_dir,
                                        expected_languages=s.languages, log=r.log)
                deep.old_base, deep.new_base = self.old_portal_url, self.new_portal_url
                for app in list(apps_old) + list(apps_new):
                    deep.known_names.update(k for k in (_norm_text(app["title"]), _norm_text(app.get("acronym", ""))) if k)
                # the signed-in user's own name/login appears in the header and is not translatable text
                deep.known_names.add(_norm_text(self.username))
                deep.known_names.update(_norm_text(t) for t in re.split(r"[^A-Za-z]+", self.username) if len(t) >= 3)
                deep_pages_tested, pairs_planned, low_conf, broken_pairs, eligible_pairs = 0, 0, 0, 0, 0
                if catalog["matched_pairs"]:
                    order_old, order_new, order_note = await self._aligned_catalog_order(deep, page_old, page_new, apps_old, apps_new)
                    if order_old is not None:
                        pairs_for_order = self._match_pairs(order_old, order_new, catalog["matched_pairs"])
                        catalog_order_findings(deep, order_old, order_new, pairs_for_order, self.old_portal_url, self.new_portal_url)
                    deep.functional.append({
                        "test_name": "Applications catalog sort alignment",
                        "target_page": self.new_portal_url + "applications.html",
                        "status": "PASS" if order_old is not None else "NOT_TESTED", "evidence": order_note})
                    canon_old = {pr[0]["direct_url"]: f"app{i}" for i, pr in enumerate(catalog["matched_pairs"])}
                    canon_new = {pr[1]["direct_url"]: f"app{i}" for i, pr in enumerate(catalog["matched_pairs"])}
                    apps_ctx = {"old_url": self.old_portal_url + "applications.html", "new_url": self.new_portal_url + "applications.html"}

                    async def noop():
                        return None
                    await announce(page_old, "Testing catalog filters", front=True)
                    await announce(page_new, "Testing catalog filters", front=True)
                    await deep._confirmed("catalog filters", lambda: deep.compare_catalog_filters(
                        page_old, page_new, apps_ctx,
                        lambda pg: self._scrape_applications(pg, apps_ctx["old_url"]),
                        lambda pg: self._scrape_applications(pg, apps_ctx["new_url"]),
                        canon_old, canon_new), noop)

                if mode != "QUICK":
                    old_status = {pg["url"]: pg["status"] for pg in disc_old["pages"]}
                    new_status = {pg["url"]: pg["status"] for pg in disc_new["pages"]}
                    candidates = [m for m in mapped_pages if m["status"] == "MAPPED" and m.get("new_url")]
                    # A page that already failed during discovery cannot be compared element by element: when the Old
                    # page fails it is no baseline, when only the New page fails it is already reported as an error.
                    healthy = [m for m in candidates if old_status.get(m["old_url"], 200) < 400 and new_status.get(m["new_url"], 200) < 400]
                    broken_pairs = len(candidates) - len(healthy)
                    low_conf = len([m for m in healthy if m.get("confidence") not in ("HIGH", "MEDIUM")])
                    pairs = [m for m in healthy if m.get("confidence") in ("HIGH", "MEDIUM")]
                    pairs.sort(key=lambda m: 0 if any(k in m["old_url"].lower() for k in DEEP_PRIORITY) else 1)
                    eligible_pairs = len(pairs)
                    pairs = pairs[:s.max_deep_pages]
                    pairs_planned = len(pairs)
                    for i, m in enumerate(pairs, 1):
                        r.check_cancelled()
                        r.advance(68 + int(27 * (i - 1) / max(1, len(pairs))))
                        r.log(f"[{i}/{len(pairs)}] comparing {urlparse(m['old_url']).path or '/'}  <->  {urlparse(m['new_url']).path or '/'}")
                        try:
                            res = await deep.compare_page_pair(page_old, page_new, m["old_url"], m["new_url"])
                            deep_pages_tested += 1 if res.get("tested") else 0
                        except asyncio.CancelledError:
                            raise
                        except Exception as e:
                            deep._sink = None
                            deep.findings.append({
                                "page_old": m["old_url"], "page_new": m["new_url"], "area": "Deep Parity",
                                "check": "Deep comparison aborted", "severity": "MEDIUM", "status": "NOT_TESTED",
                                "old_value": "-", "new_value": "-", "explanation": f"Comparison could not complete: {str(e)[:200]}",
                                "recommendation": "Re-run; investigate if repeated.", "items": []
                            })

                # PHASE 8: errors (baseline diff) + finalise
                r.phase("Evaluating results", 96)
                await announce(page_old, "Evaluating results")
                await announce(page_new, "Evaluating results")
                extra_errors = await self._check_status_regressions(mapped_pages, disc_old, disc_new)
                extra_errors += await self._probe_known_paths(page_old, page_new, ["/search.html"])

                return await self._build(
                    page_old, page_new, auth_old, auth_new,
                    {"mapped_pages": mapped_pages, "catalog": catalog, "ui_old": ui_old, "ui_new": ui_new, "doc_diffs": doc_diffs,
                     "deep": deep, "deep_pages_tested": deep_pages_tested, "pairs_planned": pairs_planned,
                     "disc_old": disc_old, "disc_new": disc_new, "extra_errors": extra_errors,
                     "not_tested_notes": not_tested_notes, "low_conf": low_conf, "recovered": recovered, "broken_pairs": broken_pairs, "eligible_pairs": eligible_pairs},
                    collector_old, collector_new)
            finally:
                for ctx in (context_old, context_new):
                    if ctx:
                        await ctx.close()
                await browser_old.close()
                await browser_new.close()

    def _scope_paths(self, mode: str) -> Tuple[Optional[List[str]], Optional[List[str]]]:
        """(old_paths, new_paths) the crawl is restricted to for partial-scope modes; None = full crawl."""
        s = self.settings
        if mode == "QUICK":
            return ["applications.html"], ["applications.html"]
        if mode == "TARGETED" and s.target_paths:
            paths = [p.lstrip("/") for p in s.target_paths]
            return paths, paths
        if mode == "INCREMENTAL":
            prev = previous_run(self.old_portal_url, self.new_portal_url, self.run_id, self.runs_dir)
            old_host = urlparse(self.old_portal_url).hostname
            urls = [u for u in previous_problem_urls(prev) if urlparse(u).hostname == old_host]
            if urls:
                self.r.log(f"INCREMENTAL: re-testing {len(urls)} page(s) that had defects in run {prev.get('run_id')}.")
                return urls, [self._to_new_url(u) for u in urls]
            self.r.log("INCREMENTAL: no earlier defects found for this portal pair; running a full validation instead.", "warn")
        if mode == "TARGETED" and not s.target_paths:
            self.r.log("TARGETED mode without target paths; running a full validation instead.", "warn")
        return None, None

    # ------------------------------------------------------------------ report assembly
    async def _safe_title(self, page: Page) -> str:
        try:
            return await page.title()
        except Exception:
            return ""

    async def _build(self, page_old, page_new, auth_old, auth_new, data: Dict[str, Any],
                     collector_old: ErrorCollector, collector_new: ErrorCollector, aborted: Optional[str] = None) -> Dict[str, Any]:
        s = self.settings
        catalog = data.get("catalog") or {"detailed": [], "missing": [], "mismatched": [], "identical": [], "additions": [], "matched_pairs": []}
        deep: Optional[DeepParityEngine] = data.get("deep")
        mapped_pages = data.get("mapped_pages", [])
        disc_old, disc_new = data.get("disc_old") or {"pages": []}, data.get("disc_new") or {"pages": []}

        regressions, preexisting = split_regressions(collector_old.snapshot(), collector_new.snapshot() + data.get("extra_errors", []))
        r_ignored = collector_old.ignored + collector_new.ignored

        deep_findings = deep.findings if deep else []
        for i, f in enumerate(deep_findings, 1):
            f["id"] = f"PAR-{i:03d}"
        accepted_map = load_accepted()
        triage = build_triage(deep_findings, data.get("deep_pages_tested", 0), accepted_map)
        covered = covered_keys(accepted_map)
        for f in deep_findings:
            f["accepted"] = is_accepted(f, covered)
        deep_issues = [f for f in deep_findings if f["status"] != "ADDED" and not f["accepted"]]
        deep_additions = [f for f in deep_findings if f["status"] == "ADDED"]

        ui_discrepancies = self._ui_discrepancies(data.get("ui_old", {}), data.get("ui_new", {}))
        mapped_count = len([m for m in mapped_pages if m["status"] == "MAPPED"])

        summary = {
            "old_portal_url": self.old_portal_url,
            "new_portal_url": self.new_portal_url,
            "old_portal_title": await self._safe_title(page_old),
            "new_portal_title": await self._safe_title(page_new),
            "old_market_code": self.old_market or "N/A",
            "new_market_code": self.new_market or "N/A",
            "old_auth_success": auth_old["authenticated"],
            "new_auth_success": auth_new["authenticated"],
            "auth_error_old": auth_old.get("error"),
            "auth_error_new": auth_new.get("error"),
            "identical_count": len(catalog["identical"]),
            "missing_count": len(catalog["missing"]),
            "mismatch_count": len(catalog["mismatched"]),
            "error_count": len(regressions),
            "ui_discrepancy_count": len(ui_discrepancies),
            "deep_parity_count": len(deep_issues),
            "deep_pages_tested": data.get("deep_pages_tested", 0),
            "deep_pages_planned": data.get("pairs_planned", 0),
            "addition_count": len(catalog["additions"]) + len(deep_additions),
            "noise_ignored_count": r_ignored,
        }

        total_old = len(disc_old["pages"])
        coverage = {
            "page_coverage_pct": round(mapped_count / total_old * 100) if total_old else None,
            "feature_coverage_pct": round(len(catalog["identical"]) / max(1, len(catalog["identical"]) + len(catalog["missing"]) + len(catalog["mismatched"])) * 100),
        }

        limitations: List[str] = []
        if disc_old.get("truncated") or disc_new.get("truncated"):
            limitations.append(f"Crawl stopped at the {s.max_pages}-page limit; pages beyond it were not compared. Increase 'Max pages' for wider coverage.")
        if data.get("low_conf"):
            limitations.append(f"{data['low_conf']} page(s) were matched only by title similarity (low confidence) and were not deep-compared; review them in the page matrix.")
        if data.get("broken_pairs"):
            limitations.append(f"{data['broken_pairs']} mapped page pair(s) were skipped in the deep comparison because a page already failed to load during discovery (Old-portal failures are not a baseline; New-only failures are listed under errors).")
        if data.get("pairs_planned") and data["pairs_planned"] < data.get("eligible_pairs", 0):
            limitations.append(f"Deep comparison covered {data['pairs_planned']} of {data['eligible_pairs']} eligible page pair(s) (limit {s.max_deep_pages}); raise 'Deep-compared pages' for more.")
        if deep and deep.suppressed:
            limitations.append(f"{len(deep.suppressed)} finding(s) did not reproduce on a confirmation re-run and were suppressed as flaky (listed in the report).")
        if preexisting:
            limitations.append(f"{len(preexisting)} error(s) also occur on the Old portal and were not counted as regressions.")
        if aborted:
            limitations.append(aborted)

        scope_note = None
        if s.test_mode != "FULL":
            scope_note = f"Partial-scope run ({s.test_mode} mode): readiness can only be confirmed by a FULL validation."

        readiness = self.readiness_gate.evaluate_readiness(
            summary, catalog["missing"], regressions, coverage, deep_issues,
            scope_note=scope_note, not_tested_notes=data.get("not_tested_notes"), limitations=limitations)

        return self.report_generator.build_full_report(
            summary=summary, mapped_pages=mapped_pages, detailed_items=catalog["detailed"], missing_items=catalog["missing"],
            errors=regressions, ui_discrepancies=ui_discrepancies, new_additions=catalog["additions"],
            mismatches=catalog["mismatched"], document_diffs=data.get("doc_diffs", []),
            functional_results=deep.functional if deep else [], readiness=readiness, deep_findings=deep_findings,
            preexisting_errors=preexisting, suppressed=deep.suppressed if deep else [], settings=s.public(),
            triage=triage, page_evidence=deep.page_evidence if deep else [],
            meta={"run_id": self.run_id, "generated_at": datetime.now().isoformat(timespec="seconds")})

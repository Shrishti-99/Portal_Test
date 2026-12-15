"""
Enterprise QA Migration Validation Orchestrator
Coordinates:
- Authentication Manager (AuthManager)
- Recursive Discovery Engine (DiscoveryEngine)
- Intelligent Mapping Engine (MappingEngine)
- Document Validation Engine (DocumentValidator)
- Functional Testing Engine (FunctionalTester)
- UI and Visual Comparison (UIComparator)
- Production Readiness Gate (ReadinessGate)
- Comprehensive Report Generator (ReportGenerator)
"""

import asyncio
import re
from typing import Dict, List, Any, Optional
from urllib.parse import urlparse
from playwright.async_api import async_playwright

from core.auth_manager import AuthManager
from core.discovery_engine import DiscoveryEngine
from core.mapping_engine import MappingEngine
from core.deep_parity import DeepParityEngine, catalog_order_findings
from core.document_validator import DocumentValidator
from core.functional_tester import FunctionalTester
from core.ui_comparator import UIComparator
from core.readiness_gate import ReadinessGate
from reports.report_generator import ReportGenerator


class PortalComparator:
    def __init__(
        self,
        old_portal_url: str,
        new_portal_url: str,
        username: str,
        password: str,
        languages: Optional[List[str]] = None,
        test_mode: str = "FULL",
        headless: bool = True
    ):
        self.old_portal_url = old_portal_url.rstrip("/") + "/"
        self.new_portal_url = new_portal_url.rstrip("/") + "/"
        self.username = username
        self.password = password
        self.languages = [l.strip().lower() for l in languages] if languages else []
        self.test_mode = test_mode
        self.headless = headless

        self.old_market = self._extract_market(self.old_portal_url)
        self.new_market = self._extract_market(self.new_portal_url)

        self.auth_manager = AuthManager(self.username, self.password)
        self.mapping_engine = MappingEngine(self.old_market, self.new_market)
        self.ui_comparator = UIComparator()
        self.readiness_gate = ReadinessGate()
        self.report_generator = ReportGenerator()

    def _extract_market(self, url: str) -> Optional[str]:
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        sub_match = re.match(r'^([a-z0-9_-]+)\.portal\.mazdaeur.com$', hostname)
        if sub_match and sub_match.group(1) not in ['portal', 'www']:
            return sub_match.group(1).lower()

        if 'portal.mazdaeur.com' in hostname:
            parts = [p for p in parsed.path.split('/') if p]
            if parts:
                return parts[0].lower()
        return None

    def _normalize_text(self, text: str) -> str:
        if not text:
            return ""
        return re.sub(r'[^a-zA-Z0-9]', '', text).lower()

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
                    path = path[len(market)+1:]
                elif path == f"/{market}":
                    path = "/"
            return path.rstrip("/") or "/"

        return url.rstrip("/")

    async def _extract_applications_universal(self, page, base_url: str) -> List[Dict[str, Any]]:
        apps_url = base_url.rstrip("/") + "/applications.html"
        try:
            await page.goto(apps_url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(2500)
            return await self._scrape_applications(page, apps_url)
        except Exception:
            return []

    async def _scrape_applications(self, page, apps_url: str) -> List[Dict[str, Any]]:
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

    async def _audit_minute_ui_features(self, page, base_url: str) -> Dict[str, Any]:
        try:
            await page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
            ui_home = await page.evaluate('''() => ({
                has_search_box: !!document.querySelector('form.searchform, #topsearch, form[action*="search"]'),
                has_quick_jump_select: !!document.querySelector('select#target_page, select[name="target_page"], .quickjump select'),
                has_recent_apps_drawer: !!document.querySelector('[data-bs-target="#offcanvasRight"], .recent-applications, #recentApplications'),
                has_user_dropdown_logout: !!document.querySelector('.dropdown-toggle, a[href*="logout"]'),
                has_breadcrumb: !!document.querySelector('nav[aria-label="breadcrumb"], .breadcrumb, .mod_breadcrumb'),
                has_mobile_toggler: !!document.querySelector('.navbar-toggler, .hamburger, [data-bs-toggle="collapse"]')
            })''')

            # Document manager
            await page.goto(base_url.rstrip("/") + "/user-manuals.html", wait_until="domcontentloaded", timeout=30000)
            ui_doc = await page.evaluate('''() => ({
                is_native_table: !!document.querySelector('table, .folder-nav'),
                is_iframe_filemanager: !!document.querySelector('iframe[src*="dialog.php"], iframe'),
                has_live_filter: !!document.querySelector('input[type="search"], input[placeholder*="Filter"]')
            })''')

            ui_home["doc_management"] = ui_doc
            return ui_home
        except Exception:
            return {}

    async def run_full_comparison(self) -> Dict[str, Any]:
        """Executes enterprise end-to-end migration validation."""
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=self.headless,
                args=["--ignore-certificate-errors"]
            )

            context_old = await browser.new_context(ignore_https_errors=True)
            context_new = await browser.new_context(ignore_https_errors=True)

            try:
                page_old = await context_old.new_page()
                page_new = await context_new.new_page()

                # Error collectors
                errors_new = []

                def handle_new_console(msg):
                    if msg.type in ["error"]:
                        errors_new.append({
                            "type": f"Console {msg.type.upper()}",
                            "browser_page_url": page_new.url,
                            "failed_resource": msg.location.get("url") if msg.location else page_new.url,
                            "human_explanation": f"JavaScript execution error on {page_new.url}: {msg.text}",
                            "reproduce_guide": f"Open {page_new.url} in browser with Console (F12) open.",
                            "recommendation": "Inspect source script."
                        })

                def handle_new_request_failed(request):
                    errors_new.append({
                        "type": f"Failed Request ({request.method})",
                        "browser_page_url": page_new.url,
                        "failed_resource": request.url,
                        "human_explanation": f"Network call from {page_new.url} to {request.url} failed ({request.failure}).",
                        "reproduce_guide": f"Check Network tab (F12) on {page_new.url}.",
                        "recommendation": "Verify endpoint availability and CORS configuration."
                    })

                page_new.on("console", handle_new_console)
                page_new.on("requestfailed", handle_new_request_failed)

                # 1. PHASE 1: Authenticate Both Portals
                auth_old = await self.auth_manager.authenticate(page_old, self.old_portal_url)
                auth_new = await self.auth_manager.authenticate(page_new, self.new_portal_url)

                # 2. PHASE 2: Recursive Discovery
                disc_engine_old = DiscoveryEngine(self.old_portal_url, max_depth=3, max_pages=40)
                disc_engine_new = DiscoveryEngine(self.new_portal_url, max_depth=3, max_pages=40)

                disc_old = await disc_engine_old.crawl(page_old)
                disc_new = await disc_engine_new.crawl(page_new)

                # 3. PHASE 3: Page & Route Mapping
                mapped_pages = self.mapping_engine.map_portals(disc_old["pages"], disc_new["pages"])

                # 4. Extract Universal Applications
                apps_old = await self._extract_applications_universal(page_old, self.old_portal_url)
                apps_new = await self._extract_applications_universal(page_new, self.new_portal_url)

                # 5. Extract Minute UI Features
                ui_old = await self._audit_minute_ui_features(page_old, self.old_portal_url)
                ui_new = await self._audit_minute_ui_features(page_new, self.new_portal_url)

                # 6. PHASE 5: Functional Testing
                fn_tester_new = FunctionalTester(page_new)
                fn_results = []
                fn_filter_results = await fn_tester_new.test_application_filters(self.new_portal_url + "applications.html")
                fn_switcher_result = await fn_tester_new.test_view_switcher(self.new_portal_url + "applications.html")
                fn_search_result = await fn_tester_new.test_search_functionality(self.new_portal_url)

                fn_results.extend(fn_filter_results)
                fn_results.append(fn_switcher_result)
                fn_results.append(fn_search_result)

                # 7. PHASE 6: Document & Link Validation
                doc_validator_new = DocumentValidator(page_new)
                doc_diffs = await doc_validator_new.compare_documents(disc_old["documents"], disc_new["documents"])

                # Check known broken endpoints on New Portal
                for path in ["/search.html"]:
                    test_url = self.new_portal_url.rstrip("/") + path
                    try:
                        resp = await page_new.goto(test_url, wait_until="domcontentloaded", timeout=12000)
                        if resp and resp.status >= 400:
                            errors_new.append({
                                "type": f"HTTP {resp.status} Page Error",
                                "browser_page_url": test_url,
                                "failed_resource": test_url,
                                "human_explanation": f"When navigating to {test_url} in your browser, the server returns an unhandled HTTP {resp.status} Not Found error.",
                                "reproduce_guide": f"Open {test_url} in browser.",
                                "recommendation": f"Add missing page alias '{path}' in Contao page structure."
                            })
                    except Exception:
                        pass

                # 8. Compare Catalog Parity
                detailed_items = []
                missing_items = []
                mismatched_targets = []
                identical_items = []
                new_additions = []

                new_indexed = {}
                for a in apps_new:
                    t_norm = self._normalize_text(a["title"])
                    a_norm = self._normalize_text(a.get("acronym", ""))
                    log_url = self.normalize_logical_url(a["direct_url"], is_old_portal=False)
                    if t_norm: new_indexed[t_norm] = a
                    if a_norm: new_indexed[a_norm] = a
                    if log_url and len(log_url) > 5: new_indexed[log_url] = a

                matched_new = set()
                matched_pairs = []

                for old_app in apps_old:
                    t_norm = self._normalize_text(old_app["title"])
                    a_norm = self._normalize_text(old_app.get("acronym", ""))
                    log_old = self.normalize_logical_url(old_app["direct_url"], is_old_portal=True)

                    matched = new_indexed.get(t_norm) or new_indexed.get(a_norm) or new_indexed.get(log_old)

                    if matched:
                        matched_pairs.append((old_app, matched))
                        matched_new.add(self._normalize_text(matched["title"]))
                        log_new = self.normalize_logical_url(matched["direct_url"], is_old_portal=False)
                        direct_old = old_app["direct_url"]
                        direct_new = matched["direct_url"]

                        if log_old.lower() == log_new.lower():
                            item = {
                                "id": f"app-{t_norm}",
                                "title": old_app["title"],
                                "category": "Applications Catalog",
                                "status": "PASS",
                                "badge_class": "badge-pass",
                                "badge_text": "Parity Match",
                                "human_verdict": "Exact Match: Verified Available and Identical",
                                "explanation": f"'{old_app['title']}' is available on both portals and routes to identical endpoints.",
                                "old_source_page": old_app["source_page"],
                                "new_source_page": matched["source_page"],
                                "old_direct_url": direct_old,
                                "new_direct_url": direct_new,
                                "impact": "None. Users experience seamless SSO launch.",
                                "recommendation": "No action needed."
                            }
                            identical_items.append(item)
                            detailed_items.append(item)
                        else:
                            item = {
                                "id": f"app-{t_norm}",
                                "title": old_app["title"],
                                "category": "Applications Catalog",
                                "status": "MISMATCH",
                                "badge_class": "badge-mismatch",
                                "badge_text": "Target URL Differs",
                                "human_verdict": "Target Endpoint Divergence",
                                "explanation": f"'{old_app['title']}' exists on both portals, but launches different destination URLs.",
                                "old_source_page": old_app["source_page"],
                                "new_source_page": matched["source_page"],
                                "old_direct_url": direct_old,
                                "new_direct_url": direct_new,
                                "impact": "Users land on different service endpoints.",
                                "recommendation": "Confirm whether New Portal URL is intentional or requires correction."
                            }
                            mismatched_targets.append(item)
                            detailed_items.append(item)
                    else:
                        direct_old = old_app["direct_url"]
                        item = {
                            "id": f"app-{t_norm}",
                            "title": old_app["title"],
                            "category": "Applications Catalog",
                            "status": "DEFECT_MISSING",
                            "badge_class": "badge-missing",
                            "badge_text": "Missing in New Portal",
                            "human_verdict": "CRITICAL REGRESSION: Application Missing in New Portal",
                            "explanation": f"'{old_app['title']}' is accessible on Old Portal ({old_app['source_page']}), but is MISSING from New Portal catalog.",
                            "old_source_page": old_app["source_page"],
                            "new_source_page": f"{self.new_portal_url}applications.html (NOT FOUND)",
                            "old_direct_url": direct_old,
                            "new_direct_url": "NOT PRESENT",
                            "impact": "Users cannot find or launch this application on New Portal.",
                            "recommendation": f"Add '{old_app['title']}' card pointing to '{direct_old}' in Contao catalog."
                        }
                        missing_items.append(item)
                        detailed_items.append(item)

                # Check New Additions
                for new_app in apps_new:
                    if self._normalize_text(new_app["title"]) not in matched_new:
                        item = {
                            "id": f"app-new-{self._normalize_text(new_app['title'])}",
                            "title": new_app["title"],
                            "category": "Applications Catalog",
                            "status": "NEW_ADDITION",
                            "badge_class": "badge-addition",
                            "badge_text": "New Addition",
                            "human_verdict": "Allowed Enhancement: New Application Added",
                            "explanation": f"'{new_app['title']}' was added in New Portal.",
                            "old_source_page": f"{self.old_portal_url}applications.html (Not present)",
                            "new_source_page": new_app["source_page"],
                            "old_direct_url": "N/A (New Feature)",
                            "new_direct_url": new_app["direct_url"],
                            "impact": "Positive enhancement.",
                            "recommendation": "Ensure user role provisioning."
                        }
                        new_additions.append(item)
                        detailed_items.append(item)

                # 9b. DEEP element-level parity (buttons, columns, ordering, sorting, filters, iframes)
                deep = DeepParityEngine()
                catalog_order_findings(deep, apps_old, apps_new, matched_pairs, self.old_portal_url, self.new_portal_url)

                canon_old = {p[0]["direct_url"]: f"app{i}" for i, p in enumerate(matched_pairs)}
                canon_new = {p[1]["direct_url"]: f"app{i}" for i, p in enumerate(matched_pairs)}
                apps_ctx = {
                    "old_url": self.old_portal_url + "applications.html",
                    "new_url": self.new_portal_url + "applications.html"
                }
                await deep.compare_catalog_filters(
                    page_old, page_new, apps_ctx,
                    lambda pg: self._scrape_applications(pg, apps_ctx["old_url"]),
                    lambda pg: self._scrape_applications(pg, apps_ctx["new_url"]),
                    canon_old, canon_new
                )

                priority = ("applications", "manual", "guide", "document", "publisher", "download")
                pairs_to_test = [m for m in mapped_pages if m["status"] == "MAPPED" and m.get("new_url")]
                pairs_to_test.sort(key=lambda m: 0 if any(k in m["old_url"].lower() for k in priority) else 1)
                deep_pages_tested = 0
                for m in pairs_to_test[:30]:
                    print(f"[DEEP] Comparing {m['old_url']} <-> {m['new_url']}")
                    try:
                        r = await deep.compare_page_pair(page_old, page_new, m["old_url"], m["new_url"])
                        deep_pages_tested += 1 if r.get("tested") else 0
                    except Exception as e:
                        deep.findings.append({
                            "page_old": m["old_url"], "page_new": m["new_url"], "area": "Deep Parity",
                            "check": "Deep comparison aborted", "severity": "MEDIUM", "status": "NOT_TESTED",
                            "old_value": "-", "new_value": "-", "explanation": f"Comparison could not complete: {str(e)[:200]}",
                            "recommendation": "Re-run; investigate if repeated.", "items": []
                        })

                deep_findings = [f for f in deep.findings if f["status"] != "ADDED"]
                deep_additions = [f for f in deep.findings if f["status"] == "ADDED"]
                for i, f in enumerate(deep.findings, 1):
                    f["id"] = f"PAR-{i:03d}"
                fn_results.extend(deep.functional)

                # 9. Minute UI Discrepancies
                ui_discrepancies = []
                if ui_old.get("has_search_box") != ui_new.get("has_search_box"):
                    ui_discrepancies.append({
                        "feature": "Header Search Bar & Input",
                        "old_status": "Present",
                        "new_status": "Removed from header",
                        "verdict": "UI Feature Removed",
                        "explanation": "Search input was removed from the New Portal header."
                    })

                if ui_old.get("has_quick_jump_select") != ui_new.get("has_quick_jump_select"):
                    ui_discrepancies.append({
                        "feature": "Quick-Jump Target Page Dropdown",
                        "old_status": "Present (<select id='target_page'>)",
                        "new_status": "Removed (Modernized)",
                        "verdict": "Legacy Dropdown Removed",
                        "explanation": "Old Portal includes quick-jump dropdown. Replaced with responsive navbar in New Portal."
                    })

                if ui_old.get("has_recent_apps_drawer") != ui_new.get("has_recent_apps_drawer"):
                    ui_discrepancies.append({
                        "feature": "Recent Applications Drawer",
                        "old_status": "Not present",
                        "new_status": "Present (Offcanvas Sidebar)",
                        "verdict": "New UX Control Added",
                        "explanation": "Slide-out drawer added for recently visited applications."
                    })

                doc_old = ui_old.get("doc_management", {})
                doc_new = ui_new.get("doc_management", {})
                if doc_old.get("is_iframe_filemanager") != doc_new.get("is_iframe_filemanager"):
                    ui_discrepancies.append({
                        "feature": "Document Manager Architecture",
                        "old_status": "Legacy Iframe Filemanager (dialog.php)",
                        "new_status": "Native Responsive Table Module",
                        "verdict": "Architectural Upgrade",
                        "explanation": "Upgraded from legacy iframe filemanager to native responsive table."
                    })

                summary = {
                    "old_portal_url": self.old_portal_url,
                    "new_portal_url": self.new_portal_url,
                    "old_portal_title": await page_old.title(),
                    "new_portal_title": await page_new.title(),
                    "old_market_code": self.old_market or "N/A",
                    "new_market_code": self.new_market or "N/A",
                    "old_auth_success": auth_old["authenticated"],
                    "new_auth_success": auth_new["authenticated"],
                    "identical_count": len(identical_items),
                    "missing_count": len(missing_items),
                    "mismatch_count": len(mismatched_targets),
                    "error_count": len(errors_new),
                    "ui_discrepancy_count": len(ui_discrepancies),
                    "deep_parity_count": len(deep_findings),
                    "deep_pages_tested": deep_pages_tested,
                    "deep_pages_planned": min(len(pairs_to_test), 30),
                    "addition_count": len(new_additions) + len(deep_additions)
                }

                coverage_metrics = {
                    "page_coverage_pct": round((len(disc_new["pages"]) / max(1, len(disc_old["pages"]))) * 100),
                    "feature_coverage_pct": round((len(identical_items) / max(1, len(apps_old))) * 100)
                }

                readiness = self.readiness_gate.evaluate_readiness(
                    summary, missing_items, errors_new, coverage_metrics, deep_findings
                )

                # Assemble Full Report
                return self.report_generator.build_full_report(
                    summary=summary,
                    mapped_pages=mapped_pages,
                    detailed_items=detailed_items,
                    missing_items=missing_items,
                    errors=errors_new,
                    ui_discrepancies=ui_discrepancies,
                    new_additions=new_additions,
                    mismatches=mismatched_targets,
                    document_diffs=doc_diffs,
                    functional_results=fn_results,
                    readiness=readiness,
                    deep_findings=deep.findings
                )

            finally:
                await context_old.close()
                await context_new.close()
                await browser.close()

"""Real-browser check: differences marked "expected" leave every comparison view and live only in the Expected list.

Needs the agent running (default http://127.0.0.1:8110/). The /api/accepted endpoint is faked inside the browser, so no
decision is written to config/accepted_differences.json.   Usage: python tools/e2e_ui_expected.py [base_url]
"""
import json
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse, parse_qs

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from reports.triage import build_triage  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8110/"
HOST = "https://xx.portal.mazdaeur.com"


def finding(fid, path, label, mark):
    return {"id": fid, "page_old": f"https://portal.mazdaeur.com/xx{path}", "page_new": HOST + path, "area": "Buttons & Controls",
            "check": f"Control present in Old: link-button '{label}' (header)", "status": "MISSING", "severity": "HIGH",
            "old_value": "Present", "new_value": "NOT FOUND", "explanation": "x", "recommendation": "y", "items": [],
            "evidence": {"old": "o.jpg", "new": "n.jpg"}, "marks": [{"side": "old", "k": mark}]}


def build_report():
    fs = [finding("PAR-001", "/x", "A", "k1"), finding("PAR-002", "/y", "A", "k1"), finding("PAR-003", "/x", "B", "k2")]
    triage = build_triage(fs, 2)
    mark = lambda k, n: {"k": k, "n": n, "found": True, "rect": {"x": 10, "y": 10, "w": 50, "h": 20}, "label": f"Mark {n}", "note": "n"}
    evidence = [{"old": "o.jpg", "new": "n.jpg", "old_clean": "oc.jpg", "new_clean": "nc.jpg", "old_url": "https://portal.mazdaeur.com/xx/x",
                 "new_url": HOST + "/x", "findings": 2, "marked_old": 2, "marked_new": 0, "marks_old": [mark("k1", 1), mark("k2", 2)], "marks_new": [], "menus": []}]
    defects = [{"defect_id": f["id"], "severity": "CRITICAL", "title": f["check"], "expected": "e", "actual": "a", "recommended_fix": "f",
                "new_url": f["page_new"], "evidence": None} for f in fs]
    return {"run_id": "r1", "summary": {}, "executive_summary": {}, "deep_parity_findings": fs, "triage": triage,
            "page_evidence": evidence, "defect_register": defects, "detailed_items": [], "page_comparison_matrix": []}, triage


def main() -> int:
    report, triage = build_report()
    key_a = next(i["key"] for i in triage["issues"] if "'A'" in i["title"])
    stored = {}
    errors, failures = [], []

    def check(name, ok, detail=""):
        print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
        if not ok:
            failures.append(name)

    def api(route):
        req = route.request
        if req.method == "POST":
            body = json.loads(req.post_data or "{}")
            stored[body["key"]] = {"title": body.get("title", ""), "note": body.get("note", "")}
        elif req.method == "DELETE":
            stored.pop(unquote(parse_qs(urlparse(req.url).query).get("key", [""])[0]), None)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(stored))

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        page.route("**/api/accepted**", api)
        page.goto(BASE)
        page.evaluate("d => { fullReportData = d; renderReport(d); }", report)
        page.wait_for_timeout(500)

        rows = lambda sel: page.locator(sel).count()
        check("before: both issues are listed", rows("#issuesBody .issue-row") == 2, rows("#issuesBody .issue-row"))
        check("before: 3 findings and 3 defects", rows("#deepTableBody tr") == 3 and rows("#defectTableBody tr") == 3)
        check("before: no 'Show accepted' switch exists", rows("#issueShowAccepted") == 0)

        page.evaluate("k => saveExpected([{ key: k, title: 'A (everywhere)' }], 'A')", key_a)
        page.wait_for_timeout(700)
        check("after: marked issue is gone from the issue list", rows("#issuesBody .issue-row") == 1, rows("#issuesBody .issue-row"))
        check("after: its findings are gone from the findings table", rows("#deepTableBody tr") == 1, rows("#deepTableBody tr"))
        check("after: its defects are gone from the defect register", rows("#defectTableBody tr") == 1 and page.inner_text("#kpiDefects") == "1")
        check("after: the headline no longer mentions 'expected'", "expected" not in page.inner_text("#triageHeadline").lower())
        page.evaluate("openCompare(0)")
        page.wait_for_timeout(300)
        check("after: its outline is gone from the screenshot legend", rows("#cmpLegendOld .lg") == 1, rows("#cmpLegendOld .lg"))
        page.evaluate("bootstrap.Modal.getInstance(document.getElementById('compareModal')).hide()")
        page.evaluate("openAccepted()")
        page.wait_for_timeout(400)
        check("the Expected list still shows it", rows("#acceptedBody tr") == 1 and "A (everywhere)" in page.inner_text("#acceptedBody"))

        page.evaluate("k => revokeKeys([k])", key_a)
        page.wait_for_timeout(500)
        check("revoked: it is back in the issue list", rows("#issuesBody .issue-row") == 2 and rows("#deepTableBody tr") == 3)

        page.evaluate("k => saveExpected([{ key: k, title: 'A (only on /x)' }], 'A')", report["triage"]["issues"][0]["pages"][0]["accept_key"])
        page.wait_for_timeout(500)
        check("page-only: the issue's other page stays listed", rows("#deepTableBody tr") == 2, rows("#deepTableBody tr"))

        # --- "always expect this kind": also covers a different difference of that kind in a later scan (another country)
        page.evaluate("ks => revokeKeys(ks)", list(stored))
        page.wait_for_timeout(500)
        page.evaluate("acceptKind('Buttons / links missing on the New portal')")
        page.wait_for_timeout(700)
        check("kind rule: every issue of that kind is hidden", rows("#issuesBody .issue-row") == 0 and "No issues" in page.inner_text("#issuesBody"))
        page.evaluate("openAccepted()")
        page.wait_for_timeout(400)
        check("kind rule: the Expected list shows one whole-kind entry", rows("#acceptedBody tr") == 1 and "Whole kind" in page.inner_text("#acceptedBody"), page.inner_text("#acceptedBody"))
        page.evaluate("bootstrap.Modal.getInstance(document.getElementById('acceptedModal')).hide()")

        future_fs = [finding("PAR-101", "/z", "Odjava", "k9")]
        future = {**report, "run_id": "r2", "deep_parity_findings": future_fs, "triage": build_triage(future_fs, 1),
                  "defect_register": [{"defect_id": "PAR-101", "severity": "CRITICAL", "title": "t", "expected": "e", "actual": "a",
                                       "recommended_fix": "f", "new_url": HOST + "/z", "evidence": None}]}
        page.evaluate("d => { fullReportData = d; renderReport(d); }", future)
        page.wait_for_timeout(800)
        check("a later scan: its new difference of that kind never shows in the issues", rows("#issuesBody .issue-row") == 0 and "No issues" in page.inner_text("#issuesBody"))
        check("a later scan: nor in the findings or the defect register", "No findings" in page.inner_text("#deepTableBody") and "Zero unresolved" in page.inner_text("#defectTableBody"))
        browser.close()

    check("no JavaScript errors", not errors, "; ".join(errors))
    print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

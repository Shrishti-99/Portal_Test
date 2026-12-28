"""Real-browser check of the scan history panel and the project-manager exports against the running agent.

Usage: python tools/e2e_ui_history.py [base_url]     (needs at least one saved run under runs/)
"""
import io
import sys
import urllib.request

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8110/").rstrip("/")
failures, errors = [], []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(accept_downloads=True, viewport={"width": 1400, "height": 900})
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(BASE + "/")
        page.wait_for_selector("#historyList .list-group-item")
        rows = page.locator("#historyList .list-group-item")
        n = rows.count()
        check("history lists at most the last 3 scans", 1 <= n <= 3, n)
        check("results are hidden until a scan is loaded", not page.is_visible("#resultsSection"))

        for i in range(n):
            page.locator("#historyList button").nth(i).click()
            page.wait_for_selector("#resultsSection", state="visible", timeout=90000)
            page.wait_for_function("document.querySelector('#savedBanner').style.display === 'flex'", timeout=90000)
            page.wait_for_timeout(600)
            run_id = page.evaluate("fullReportData.run_id")
            check(f"scan {i + 1} ({run_id}) loads and shows its banner", page.is_visible("#savedBanner") and run_id in page.inner_text("#savedBanner"))
            check(f"scan {i + 1}: the loaded button reads 'Showing'", "Showing" in page.inner_text("#historyList"))
            check(f"scan {i + 1}: gate banner and issues render", page.inner_text("#readinessGateBanner").strip() != "" and page.locator("#issuesBody").count() == 1)
            page.reload()
            page.wait_for_selector("#historyList .list-group-item")

        page.locator("#historyList button").first.click()
        page.wait_for_selector("#resultsSection", state="visible")
        page.wait_for_function("document.querySelector('#savedBanner').style.display === 'flex'", timeout=90000)
        page.fill("#username", "someone@example.com")
        old_url, new_url = page.evaluate("[fullReportData.summary.old_portal_url, fullReportData.summary.new_portal_url]")
        check("the results offer a 'Fix in Contao' button", page.locator("button:has-text('Fix in Contao')").count() == 1)
        page.locator("button:has-text('Fix in Contao')").click()
        page.wait_for_url("**/config?*", timeout=20000)
        page.wait_for_selector("#old_portal_url")
        page.wait_for_function("document.getElementById('derivedBackends').innerText.includes('/contao')")
        check("Fix in Contao opens the configuration page with both portals and the user name filled in",
              page.input_value("#old_portal_url") == old_url and page.input_value("#new_portal_url") == new_url and page.input_value("#username") == "someone@example.com",
              f"{page.input_value('#old_portal_url')} | {page.input_value('#new_portal_url')}")
        check("the password is not carried over", page.input_value("#password") == "")
        derived = page.inner_text("#derivedBackends")
        check("old Contao is <portal>/xxxx/contao and new Contao is <host>/contao", old_url.rstrip("/") + "/contao" in derived and new_url.rstrip("/") + "/contao" in derived, derived)
        check("a hint explains the order: check, plan, approve, apply", page.is_visible("#handoffBox") and "Check access only" in page.inner_text("#handoffBox"))
        page.select_option("#mode", "CHECK")
        check("check mode needs no confirmations", not page.is_visible("#envBox"))
        page.select_option("#mode", "APPLY_AUTO")
        check("apply mode asks for the confirmations", page.is_visible("#envBox"))
        page.goto(BASE + "/")
        page.wait_for_selector("#historyList .list-group-item")
        page.locator("#historyList button").first.click()
        page.wait_for_selector("#resultsSection", state="visible")
        page.wait_for_function("document.querySelector('#savedBanner').style.display === 'flex'", timeout=90000)
        run_id = page.evaluate("fullReportData.run_id")

        page.evaluate("closeSavedRun()")
        check("Close hides the saved scan", not page.is_visible("#resultsSection") and not page.is_visible("#savedBanner"))
        page.locator("#historyList button").first.click()
        page.wait_for_selector("#resultsSection", state="visible")

        with page.expect_download(timeout=180000) as dl:
            page.evaluate("exportRun('html')")
        path = dl.value.path()
        text = open(path, encoding="utf-8").read()
        check("web page downloads as a .html file", dl.value.suggested_filename.endswith(".html"), dl.value.suggested_filename)
        check("web page has screenshots embedded", "data:image/jpeg;base64," in text, f"{len(text) // 1024} KB")

        with ctx.expect_page() as popup:
            page.evaluate("viewExportHtml()")
        view = popup.value
        view.wait_for_load_state("load", timeout=180000)
        check("view-in-tab shows the page", view.locator("table tr").count() > 0 and view.locator("img.shot").count() > 0)
        if view.locator("img.shot").count():
            view.locator("img.shot").first.click()
            check("clicking a picture opens it full size", view.is_visible("#lb"))
            view.keyboard.press("Escape")
            check("Esc closes the full-size view", not view.is_visible("#lb"))
        browser.close()

    req = urllib.request.urlopen(f"{BASE}/api/runs/{run_id}/export?format=html&view=true", timeout=180)
    check("view=true is served inline with a no-network CSP", req.headers["Content-Disposition"].startswith("inline") and "default-src 'none'" in req.headers["Content-Security-Policy"])
    req = urllib.request.urlopen(f"{BASE}/api/runs/{run_id}/export?format=html", timeout=180)
    check("plain export is an attachment", req.headers["Content-Disposition"].startswith("attachment"))

    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(urllib.request.urlopen(f"{BASE}/api/runs/{run_id}/export?format=xlsx", timeout=300).read()))
    ws = book["Issue tracker"]
    pics, full = len(ws._images), len(book["Screenshots"]._images) if "Screenshots" in book.sheetnames else 0
    check("Excel has a picture in the rows and the same number full-size", pics > 0 and pics == full, f"{pics} / {full}")
    check("Excel pictures are readable (wide, not 440px)", pics > 0 and ws._images[0].width >= 500, ws._images[0].width if pics else 0)

    check("no JavaScript errors", not errors, "; ".join(errors))
    print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

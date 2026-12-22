"""
Browser test of the /config page against MOCK Contao backends (see e2e_mock_contao.py). Starts the real app in-process.
Usage:  python tools/e2e_ui_mock.py <output-file> <screenshot-prefix>
"""

import asyncio
import os
import socket
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

os.environ["PORTAL_ALLOWED_HOSTS"] = "127.0.0.1"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

import e2e_mock_contao as mock  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def main(out, shot):
    log = open(out, "w", encoding="utf-8")
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        log.write(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}\n")
        log.flush()

    tmp = Path(tempfile.mkdtemp(prefix="e2e_ui_"))
    certs = mock.make_cert(tmp)
    old_state, new_state = mock.mock_state(False), mock.mock_state(True)
    old_srv, new_srv = mock.serve(old_state, certs), mock.serve(new_state, certs)
    old_url, new_url = (f"https://127.0.0.1:{s.server_address[1]}/" for s in (old_srv, new_srv))

    import config_api
    config_api.CONFIG_RUNS_DIR = tmp / "runs"   # keep test output out of the repo
    import app as app_module
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app_module.app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.2)
    base = f"http://127.0.0.1:{port}"

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1500, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(base + "/config")
        await page.wait_for_selector("#old_portal_url")
        check("page loads with the parity-style form", await page.locator("#old_portal_url").input_value() != "" and await page.locator("#mode").count() == 1)
        await page.screenshot(path=shot + "_form.png")

        # validation: apply modes need the environment confirmation
        await page.fill("#old_portal_url", old_url)
        await page.fill("#new_portal_url", new_url)
        await page.fill("#username", "admin")
        await page.fill("#password", "pw")
        await page.evaluate("document.getElementById('watch_live').checked = false; document.getElementById('ignore_tls_errors').checked = true; document.getElementById('slow_mo_ms').value = 0;")
        dialogs = []
        page.on("dialog", lambda d: (dialogs.append(d.message), asyncio.ensure_future(d.dismiss())))
        await page.click("#btnStart")
        await page.wait_for_timeout(1500)
        check("apply without confirmation is refused", any("Confirm that the New Portal" in d for d in dialogs), str(dialogs[:1]))
        check("form is shown again after refusal", await page.locator("#formCard").is_visible())

        await page.check("#confirm_environment")
        await page.fill("#password", "pw")
        await page.click("#btnStart")

        # 1st question: sensitive field (alias) - approve the proposed old value
        await page.wait_for_selector("#questionBox", state="visible", timeout=150000)
        qtext = await page.inner_text("#questionBox")
        check("approval question shows the proposal", "Alias" in qtext and "home" in qtext and "start" in qtext, qtext[:120].replace("\n", " "))
        check("nothing applied before approval", new_state["pages"][102][1]["alias"] == "start")
        await page.click("#questionBox button:has-text('Approve and apply')")
        # 2nd question: new field - the operator picks a value
        await page.wait_for_function("document.getElementById('questionBox').style.display !== 'none' && document.getElementById('qValue')", timeout=120000)
        qtext = await page.inner_text("#questionBox")
        check("new-field question offers the field's options", "Searchable" in qtext and "only in the new Contao" in qtext)
        await page.select_option("#qValue", "yes")
        await page.click("#questionBox button:has-text('Apply this value')")

        await page.wait_for_selector("#resultsSection", state="visible", timeout=150000)
        check("results appear after the live run", True)
        tiles = {k: await page.inner_text(i) for k, i in (("applied", "#kpiApplied"), ("ok", "#kpiOk"), ("human", "#kpiHuman"), ("problem", "#kpiProblem"))}
        check("tiles: 6 applied, 0 problems", tiles["applied"] == "6" and tiles["problem"] == "0", str(tiles))
        home = new_state["pages"][102][1]
        check("new portal really changed", new_state["pages"][101][1]["urlSuffix"] == ".html" and new_state["modules"][21][1]["pages"] == "105,104"
              and new_state["articles"][31][1]["inColumn"] == "hero_section" and home["description"] == "Welcome to MMUK"
              and home["alias"] == "home" and all(p[1]["searchable"] == "yes" for p in new_state["pages"].values()))
        check("protected field untouched", home["published"] == "")
        check("old portal untouched", old_state["saves"] == 0)
        check("password not left in the form", await page.locator("#password").input_value() == "")
        rows = await page.locator("#itemsBody tr").count()
        check("item table filled", rows >= 20, f"rows={rows}")
        await page.screenshot(path=shot + "_results.png", full_page=True)

        await page.select_option("#sectionFilter", "pages")
        shown_pages = await page.locator("#itemsBody tr").count()
        check("section filter works", 0 < shown_pages < rows, f"{shown_pages} of {rows}")
        await page.select_option("#sectionFilter", "")
        await page.click("#tile-HUMAN")
        check("tile click filters the table", await page.locator("#itemFilter").input_value() == "HUMAN")
        await page.select_option("#itemFilter", "ALL")
        await page.locator("#itemsBody tr", has_text="Pages: field-by-field").first.click()
        await page.wait_for_selector("#itemModal.show")
        mtext = await page.inner_text("#mBody")
        check("section detail shows records, protected fields and missing form sections",
              "Published" in mtext and "Expert settings" in mtext and "Save and close" in mtext and "identical" in mtext)
        await page.screenshot(path=shot + "_section.png")
        await page.click("#itemModal .btn-close")
        await page.wait_for_selector("#itemModal", state="hidden")
        await page.select_option("#itemFilter", "APPLIED")
        await page.locator("#itemsBody tr", has_text="social icons").first.click()
        await page.wait_for_selector("#itemModal.show")
        await page.wait_for_timeout(600)
        imgs = await page.locator("#mBody img.shot").count()
        loaded = await page.evaluate("Array.from(document.querySelectorAll('#mBody img.shot')).every(i => i.complete && i.naturalWidth > 0)")
        check("detail modal shows old/new/before/after screenshots", imgs >= 4 and loaded, f"images={imgs} loaded={loaded}")
        await page.screenshot(path=shot + "_modal.png")
        await page.click("#itemModal .btn-close")
        await page.wait_for_selector("#itemModal", state="hidden")

        for fmt, needle in (("html", "Portal configuration report"), ("csv", "SOP,Step,Status"), ("json", '"kind": "configuration"')):
            href = await page.get_attribute(f"#export{fmt.capitalize()}", "href")
            text = await page.evaluate("async h => { const r = await fetch(h); return [r.status, r.headers.get('content-disposition'), (await r.text())]; }", href)
            check(f"export {fmt}", text[0] == 200 and "attachment" in (text[1] or "") and needle in text[2], f"status={text[0]} size={len(text[2])}")
            if fmt == "html":
                check("html export embeds screenshots, no password", "data:image/jpeg;base64," in text[2] and "pw" not in text[2].replace("pwd", "").split("base64")[0][-0:])
        bad = await page.evaluate("async () => (await fetch('/api/config/runs/cfg-1/export.html')).status")
        trav = await page.evaluate("async () => (await fetch('/api/config/runs/..%2F..%2Fapp/evidence/x_old.jpg')).status")
        check("unknown run / traversal rejected", bad == 404 and trav == 404, f"{bad},{trav}")

        await page.reload()
        await page.wait_for_selector("#old_portal_url")
        check("refresh clears results and credentials", not await page.locator("#resultsSection").is_visible()
              and await page.locator("#username").input_value() == "" and await page.locator("#itemsBody tr").count() == 0)
        check("no JavaScript errors", not errors, str(errors[:2]))
        await browser.close()
    log.write("RESULT " + ("ALL PASS" if all(results) else "SOME FAILED") + "\n")
    log.close()
    os._exit(0)


if __name__ == "__main__":
    try:
        asyncio.run(main(sys.argv[1], sys.argv[2]))
    except Exception:
        Path(sys.argv[1]).write_text("CRASH\n" + traceback.format_exc(), encoding="utf-8")
        os._exit(1)

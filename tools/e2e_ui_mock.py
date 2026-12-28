"""
Browser test of the /config page against MOCK Contao backends (see e2e_mock_contao.py). Starts the real app in-process.
Walks the controlled workflow as a person would: refused apply, plan only, approval by a second person, apply bound to the plan
(answering both questions, remembering one), exports and backup, then Undo.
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
from contao_config import decisions as decisions_store  # noqa: E402
from contao_config import parameters as parameters_store  # noqa: E402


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
    decisions_store.DECISIONS_PATH = tmp / "decisions.json"        # keep the repository's config untouched
    parameters_store.PARAMETERS_PATH = tmp / "parameters.json"
    certs = mock.make_cert(tmp)
    old_state, new_state = mock.mock_state(False), mock.mock_state(True)
    old_srv, new_srv = mock.serve(old_state, certs), mock.serve(new_state, certs)
    old_url, new_url = (f"https://127.0.0.1:{s.server_address[1]}/" for s in (old_srv, new_srv))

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
    home = lambda: new_state["pages"][102][1]  # noqa: E731

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1500, "height": 1000})
        errors, dialogs = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: (dialogs.append(d.message), asyncio.ensure_future(d.accept())))
        await page.goto(base + "/config")
        await page.wait_for_selector("#old_portal_url")
        check("page loads; plan-only is the default mode", await page.locator("#mode").input_value() == "PLAN")
        await page.fill("#old_portal_url", old_url)
        await page.fill("#new_portal_url", new_url)
        await page.fill("#username", "admin")
        await page.fill("#password", "pw")
        await page.evaluate("document.getElementById('watch_live').checked = false; document.getElementById('ignore_tls_errors').checked = true; document.getElementById('slow_mo_ms').value = 0;")

        # --- check access only: sign-in and read access, nothing compared or written
        await page.select_option("#mode", "CHECK")
        check("check mode: confirmations hidden, button says 'Check access'",
              not await page.is_visible("#envBox") and "Check access" in await page.inner_text("#btnStartText"))
        derived = await page.inner_text("#derivedBackends")
        check("the Contao addresses that will be opened are shown", derived.count("/contao") == 2, derived[:160])
        await page.fill("#password", "pw")
        await page.click("#btnStart")
        await page.wait_for_selector("#resultsSection", state="visible", timeout=120000)
        banner = await page.inner_text("#verdictBanner")
        check("check access: ACCESS OK and nothing written", "ACCESS OK" in banner and new_state["saves"] == 0 and old_state["saves"] == 0, banner[:140])
        body = await page.inner_text("#itemsBody")
        check("check access lists both backends and no comparison items", "NEW Contao backend" in body and "OLD Contao backend" in body and "Page tree" not in body)
        check("check access shows no apply controls or plan review",
              await page.locator("#planReviewBox button").count() == 0 and "Backup" not in await page.inner_text("#controlsBox"))

        # --- applying is gated
        await page.select_option("#mode", "APPLY_AUTO")
        for expect, setup in (("Confirm that the New Portal", None), ("backup", "confirm_environment"), ("approved plan", "confirm_backup")):
            if setup:
                await page.check("#" + setup)
            dialogs.clear()
            await page.fill("#password", "pw")
            await page.click("#btnStart")
            await page.wait_for_function("document.getElementById('formCard').style.display !== 'none'", timeout=20000)
            await page.wait_for_timeout(500)
            check(f"apply refused: {expect}", any(expect.lower() in d.lower() for d in dialogs), str(dialogs[:1]))

        # --- plan only, then second-person approval
        await page.select_option("#mode", "PLAN")
        await page.fill("#password", "pw")
        await page.click("#btnStart")
        await page.wait_for_selector("#resultsSection", state="visible", timeout=150000)
        await page.wait_for_selector("#reviewerName", timeout=20000)
        check("plan run shows 4 planned changes and saved nothing", await page.inner_text("#kpiPlanned") == "4" and new_state["saves"] == 0)
        await page.fill("#reviewerName", "admin")
        await page.click("#planReviewBox button:has-text('Approve plan')")
        await page.wait_for_function("document.getElementById('reviewError') && document.getElementById('reviewError').textContent.length > 0")
        check("operator cannot approve their own plan", "different person" in await page.inner_text("#reviewError"))
        await page.fill("#reviewerName", "Reviewer B")
        await page.click("#planReviewBox button:has-text('Approve plan')")
        await page.wait_for_selector("#planReviewBox :text('Approved by Reviewer B')", timeout=20000)
        check("plan approved by a second person", True)
        await page.screenshot(path=shot + "_plan.png", full_page=True)

        # --- apply bound to the approved plan
        await page.click("#planReviewBox button:has-text('Use this plan to apply')")
        await page.wait_for_function("document.getElementById('plan_run_id').value.startsWith('cfg-')", timeout=20000)
        check("approved plan is selected for the apply", await page.locator("#mode").input_value() == "APPLY_AUTO")
        await page.fill("#password", "pw")
        await page.click("#btnStart")
        await page.wait_for_selector("#questionBox", state="visible", timeout=150000)
        await page.select_option("#qRemember", "all")
        await page.click("#questionBox button:has-text('Approve and apply')")
        await page.wait_for_function("document.getElementById('questionBox').style.display !== 'none' && document.getElementById('qValue')", timeout=120000)
        await page.select_option("#qValue", "yes")
        await page.click("#questionBox button:has-text('Apply this value')")
        await page.wait_for_selector("#resultsSection", state="visible", timeout=200000)
        await page.wait_for_selector("#controlsBox :text('approved by')", timeout=20000)
        tiles = {k: await page.inner_text(i) for k, i in (("applied", "#kpiApplied"), ("problem", "#kpiProblem"))}
        check("apply performed the approved plan: 6 applied, 0 problems", tiles["applied"] == "6" and tiles["problem"] == "0", str(tiles))
        check("values written", home()["description"] == "Welcome to MMUK" and home()["alias"] == "home" and new_state["pages"][101][1]["urlSuffix"] == ".html"
              and all(p[1]["searchable"] == "yes" for p in new_state["pages"].values()))
        ctl = await page.inner_text("#controlsBox")
        check("controls summary: approver, backup, account", "Reviewer B" in ctl and "Backup" in ctl and "limited editing rights" in ctl, ctl.replace("\n", " ")[:160])
        check("old portal untouched", old_state["saves"] == 0)
        await page.select_option("#sectionFilter", "")
        body = await page.inner_text("#itemsBody")
        check("verification pass and public-side check listed", "Verification pass" in body and "Public-side verification" in body and "Open questions" in body)
        await page.screenshot(path=shot + "_results.png", full_page=True)

        for fmt, needle in (("Html", "Portal configuration report"), ("Csv", "SOP,Step,Status"), ("Json", '"kind": "configuration"'), ("Backup", '"records"')):
            href = await page.get_attribute(f"#export{fmt}", "href")
            res = await page.evaluate("async h => { const r = await fetch(h); return [r.status, r.headers.get('content-disposition'), (await r.text())]; }", href)
            check(f"export {fmt.lower()}", res[0] == 200 and "attachment" in (res[1] or "") and needle in res[2], f"status={res[0]} size={len(res[2])}")
            if fmt == "Html":
                check("html export shows the approver and embeds screenshots", "Reviewer B" in res[2] and "data:image/jpeg;base64," in res[2])

        # --- remembered decision and SOP parameters panel
        await page.click("#settingsCard a[href='#settingsBody']")
        await page.wait_for_selector("#decisionList table", timeout=10000)
        check("remembered decision listed", "alias" in (await page.inner_text("#decisionList")).lower())
        await page.fill(".param-input[data-param='hero_css_class']", "hero-section")
        await page.click("#settingsBody button:has-text('Save parameters')")
        await page.wait_for_selector("#paramMsg :text('Saved')", timeout=10000)
        check("SOP parameter saved", parameters_store.load(tmp / "parameters.json")["default"].get("hero_css_class") == "hero-section")

        # --- revert: listed, preview first, then only some changes, then the rest
        await page.wait_for_selector("#undoBtn", state="visible", timeout=20000)
        await page.wait_for_function("document.getElementById('revertList').innerText.includes('Can be reverted')", timeout=20000)
        check("the run appears under 'Revert Contao changes' as revertable", "verified change" in await page.inner_text("#revertList"))
        await page.click("#undoBtn")
        await page.wait_for_selector("#undoModal.show")
        await page.wait_for_function("document.querySelectorAll('.undo-box').length >= 3")
        modal_text = await page.inner_text("#undoChanges")
        check("the revert list shows each change with current value -> restored value", "Pages: Home" in modal_text and "description" in modal_text and "\u2192" in modal_text, modal_text[:160])
        await page.fill("#undoUser", "admin")
        await page.fill("#undoPass", "pw")
        await page.click("#undoPreview")
        await page.wait_for_function("document.getElementById('verdictBanner').innerText.includes('PREVIEW')", timeout=200000)
        check("preview saved nothing", home()["description"] == "Welcome to MMUK" and new_state["pages"][101][1]["urlSuffix"] == ".html")
        check("preview is labelled and lists the restores", "Preview only" in await page.inner_text("#controlsBox") and "Restore:" in await page.inner_text("#itemsBody"))
        await page.screenshot(path=shot + "_preview.png", full_page=True)

        await page.wait_for_function("document.getElementById('revertList').innerText.includes('Can be reverted')", timeout=20000)
        await page.click("#revertList button:has-text('Review')")
        await page.wait_for_selector("#undoModal.show")
        await page.wait_for_function("document.querySelectorAll('.undo-box').length >= 3")
        await page.uncheck("#undoAll")
        await page.check("label:has-text('Pages: Home') .undo-box")
        await page.fill("#undoUser", "admin")
        await page.fill("#undoPass", "pw")
        await page.click("#undoGo")
        await page.wait_for_function("document.getElementById('undoError').textContent.includes('confirmation')", timeout=10000)
        check("a real revert needs the confirmation", home()["description"] == "Welcome to MMUK")
        await page.check("#undoConfirm")
        await page.click("#undoGo")
        await page.wait_for_function("document.getElementById('verdictBanner').innerText.includes('restored and verified')", timeout=200000)
        check("only the chosen change was reverted", home()["description"] == "" and new_state["pages"][101][1]["urlSuffix"] == ".html"
              and all(p[1]["searchable"] == "yes" for p in new_state["pages"].values()))
        await page.wait_for_function("document.getElementById('revertList').innerText.includes('Partly reverted')", timeout=20000)
        check("the list shows the run as partly reverted", True)

        await page.wait_for_selector("#undoBtn", state="visible", timeout=20000)
        check("the rest can still be reverted from the results", "Revert the remaining" in await page.inner_text("#undoBtnText"))
        await page.click("#undoBtn")
        await page.wait_for_selector("#undoModal.show")
        await page.wait_for_function("document.querySelectorAll('.undo-box:not(:disabled)').length >= 2")
        await page.fill("#undoUser", "admin")
        await page.fill("#undoPass", "pw")
        await page.check("#undoConfirm")
        await page.click("#undoGo")
        await page.wait_for_function("document.getElementById('verdictBanner').innerText.includes('restored and verified')", timeout=200000)
        check("the rest was reverted: every value is back", home()["description"] == "" and home()["alias"] == "start" and new_state["pages"][101][1]["urlSuffix"] == ""
              and new_state["modules"][21][1]["pages"] == "" and all(p[1]["searchable"] == "" for p in new_state["pages"].values()),
              f"desc={home()['description']!r} alias={home()['alias']!r} suffix={new_state['pages'][101][1]['urlSuffix']!r} social={new_state['modules'][21][1]['pages']!r} "
              f"searchable={[p[1]['searchable'] for p in new_state['pages'].values()]} banner={(await page.inner_text('#verdictBanner'))[:200]!r}")
        check("revert run has no problems", await page.inner_text("#kpiProblem") == "0")
        await page.wait_for_timeout(1500)
        src_run = (await page.inner_text("#verdictBanner")).split("of run ")[1].split(" ")[0]       # earlier e2e runs may still be listed
        row = page.locator(f"#revertList .list-group-item:has-text('{src_run}')")
        check("the list shows the run as reverted and offers nothing more", "Reverted" in await row.inner_text() and await row.locator("button:not([disabled])").count() == 0,
              (await row.inner_text())[:200])
        await page.screenshot(path=shot + "_undo.png", full_page=True)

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

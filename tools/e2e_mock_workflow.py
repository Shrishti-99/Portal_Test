"""
End-to-end check of the controlled workflow against MOCK Contao backends (real Chromium + the real driver):
plan -> second-person approval -> apply bound to the plan -> backup -> verification pass -> public-side check
-> remembered decision reused -> undo (and a second undo refused).

Usage:  python tools/e2e_mock_workflow.py <output-file>
"""

import asyncio
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import e2e_mock_contao as mock  # noqa: E402
from contao_config import plan  # noqa: E402
from contao_config.sync import ConfigSync, SyncSettings  # noqa: E402
from contao_config.undo import ConfigUndo, undo_state  # noqa: E402

PLAN_ID, APPLY_ID, SECOND_ID = "cfg-20261201-000001", "cfg-20261201-000002", "cfg-20261201-000003"


def make(old_url, new_url, mode, tmp, run_id, approved=None):
    return ConfigSync(old_url, new_url, "admin", "pw", settings=SyncSettings(mode=mode, headless=True, slow_mo_ms=0, ignore_tls_errors=True),
                      runs_dir=tmp / "runs", run_id=run_id, approved_plan=approved, decisions_path=tmp / "decisions.json",
                      parameters_path=tmp / "parameters.json")


async def main(out):
    log = open(out, "w", encoding="utf-8")
    checks = []

    def check(name, ok, detail=""):
        checks.append(ok)
        log.write(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}\n")
        log.flush()

    tmp = Path(tempfile.mkdtemp(prefix="e2e_flow_"))
    certs = mock.make_cert(tmp)
    old_state, new_state = mock.mock_state(False), mock.mock_state(True)
    old_srv, new_srv = mock.serve(old_state, certs), mock.serve(new_state, certs)
    old_url, new_url = (f"https://127.0.0.1:{s.server_address[1]}/" for s in (old_srv, new_srv))
    runs = tmp / "runs"
    answers = {"q-pages-alias": ("apply", None, "all"), "q-pages-searchable-new": ("apply", "yes", "no")}

    async def drive(sync, ans):
        task = asyncio.create_task(sync.run())
        seen = []
        while not task.done():
            q = sync.pending_question
            if q and q["id"] not in seen:
                seen.append(q["id"])
                a = ans.get(q["id"], ("skip", None, "no"))
                assert sync.answer_question(q["id"], a[0], a[1], a[2]) is None
            await asyncio.sleep(0.1)
        return seen, task.result()

    home = lambda: new_state["pages"][102][1]  # noqa: E731

    # 1. plan only
    plan_report = await make(old_url, new_url, "PLAN", tmp, PLAN_ID).run()
    check("plan run wrote nothing", new_state["saves"] == 0 and plan_report["tiles"]["planned"] == 4, str(plan_report["tiles"]))
    check("plan.json has a fingerprint", bool(plan_report["plan"]["fingerprint"]))
    approval, err = plan.approve(runs, PLAN_ID, "admin")
    check("the operator cannot approve their own plan", approval is None and "different person" in err, str(err))
    approval, err = plan.approve(runs, PLAN_ID, "Reviewer B")
    check("a second person approves the plan", err is None and approval["reviewer"] == "Reviewer B")
    approved, why = plan.approved_plan_for(runs, PLAN_ID, old_url, new_url, ["pages", "modules", "articles", "layouts"])
    check("approved plan may govern an apply", why is None, str(why))

    # 2. apply exactly the approved plan
    seen, report = await drive(make(old_url, new_url, "APPLY_AUTO", tmp, APPLY_ID, approved), answers)
    items = {i["id"]: i for i in report["items"]}
    for i in report["items"]:
        log.write(f"  [{i['sop']}] {i['status']:<11} {i['title']} :: {i['message'][:100]}\n")
    check("apply performed the plan (3 SOP + description + alias + searchable)", report["tiles"]["applied"] == 6 and report["tiles"]["problems"] == 0, str(report["tiles"]))
    check("report records the approver", report["controls"]["plan"]["reviewer"] == "Reviewer B")
    check("values written", home()["description"] == "Welcome to MMUK" and home()["alias"] == "home" and new_state["pages"][101][1]["urlSuffix"] == ".html")
    check("full-form backups written before the writes", len(list((runs / APPLY_ID / "backup").glob("*.json"))) >= 6, str(len(list((runs / APPLY_ID / "backup").glob("*.json")))))
    check("verification pass confirms", items["verification"]["status"] == "ALREADY_OK", items["verification"]["message"])
    check("public-side check matches", items["public-check"]["status"] == "ALREADY_OK", items["public-check"]["message"][:120])
    check("decision remembered for all markets", "q-pages-alias" in seen)

    # 3. undo
    before_undo = undo_state(runs, APPLY_ID)
    check("run is undoable", before_undo["undoable"] and before_undo["steps"] >= 6, str(before_undo))
    undo = ConfigUndo(APPLY_ID, "admin", "pw", settings=SyncSettings(headless=True, slow_mo_ms=0, ignore_tls_errors=True), runs_dir=runs)
    undo_report = await undo.run()
    check("undo restored every value", home()["description"] == "" and home()["alias"] == "start" and new_state["pages"][101][1]["urlSuffix"] == ""
          and new_state["modules"][21][1]["pages"] == "" and new_state["articles"][31][1]["inColumn"] == "header"
          and all(p[1]["searchable"] == "" for p in new_state["pages"].values()), undo_report["verdict"])
    check("undo verified by read-back, no problems", undo_report["tiles"]["problems"] == 0 and undo_report["tiles"]["applied"] >= 6, str(undo_report["tiles"]))
    check("second undo refused", not undo_state(runs, APPLY_ID)["undoable"])
    check("old portal never written", old_state["saves"] == 0)

    # 4. remembered decision reused (alias no longer asked)
    seen2, report2 = await drive(make(old_url, new_url, "APPLY_AUTO", tmp, SECOND_ID), {"q-pages-searchable-new": ("apply", "yes", "no")})
    item = {i["id"]: i for i in report2["items"]}["q-pages-alias"]
    check("remembered alias decision reused without asking", "q-pages-alias" not in seen2 and item["status"] == "APPLIED" and "stored decision" in item["message"], f"{seen2} {item['message']}")
    log.write("RESULT " + ("ALL PASS" if all(checks) else "SOME FAILED") + "\n")
    log.close()


if __name__ == "__main__":
    try:
        asyncio.run(main(sys.argv[1]))
    except Exception:
        Path(sys.argv[1]).write_text("CRASH\n" + traceback.format_exc(), encoding="utf-8")

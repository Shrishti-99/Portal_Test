import asyncio
import json

import pytest

from contao_config import parameters, plan
from contao_config.public_check import compare_public, footer_texts, internal_links, social_hosts, suffix_problems
from contao_config.sync import ConfigSync, SyncSettings
from contao_config.undo import ConfigUndo, list_revertable, undo_state
from test_config_sections_sync import by_id, standard_sites
from test_config_sync import standard
from test_contao_config import FakeDriver, aio

OLD_BE, NEW_BE = "https://old.example.test/contao", "https://new.example.test/contao"
OLD_URL, NEW_URL = "https://portal.mazdaeur.com/mme/", "https://mme.portal.mazdaeur.com/"
PLAN_ID, APPLY_ID, UNDO_SRC = "cfg-20261201-000001", "cfg-20261201-000002", "cfg-20261201-000003"


def mk(old, new, mode, tmp, run_id=APPLY_ID, approved=None, sections=("pages",), checker=None, **kw):
    async def factory(label, _url):
        return FakeDriver(old if label.startswith("OLD") else new)

    st = SyncSettings(mode=mode, headless=True, old_backend_url=OLD_BE, new_backend_url=NEW_BE, sections=list(sections), **kw)
    return ConfigSync(OLD_URL, NEW_URL, "user", "pw", settings=st, runs_dir=tmp, run_id=run_id, driver_factory=factory,
                      approved_plan=approved, decisions_path=tmp / "decisions.json", parameters_path=tmp / "parameters.json",
                      public_checker=checker)


async def drive(sync, answers):
    """answers[qid] = (decision, value[, remember])."""
    task = asyncio.create_task(sync.run())
    seen = []
    while not task.done():
        q = sync.pending_question
        if q and q["id"] not in seen:
            seen.append(q["id"])
            a = answers.get(q["id"], ("skip", None))
            assert sync.answer_question(q["id"], a[0], a[1], a[2] if len(a) > 2 else "no") is None
        await asyncio.sleep(0.02)
    return seen, task.result()


def approved_plan(tmp, old, new, reviewer="Bob Reviewer"):
    aio(mk(old, new, "PLAN", tmp, PLAN_ID).run())
    approval, error = plan.approve(tmp, PLAN_ID, reviewer)
    assert error is None
    approved, why = plan.approved_plan_for(tmp, PLAN_ID, OLD_URL, NEW_URL, ["pages"])
    assert why is None
    return approved


# ---------------------------------------------------------------- 1. plan review
def test_plan_only_run_writes_a_fingerprinted_plan_and_changes_nothing(tmp_path):
    old, new = standard_sites()
    report = aio(mk(old, new, "PLAN", tmp_path, PLAN_ID).run())
    p = json.loads((tmp_path / PLAN_ID / "plan.json").read_text())
    assert p["mode"] == "PLAN" and p["operator"] == "user" and p["fingerprint"] == report["plan"]["fingerprint"]
    assert {c["id"] for c in p["changes"]} >= {"pages-102"} and {q["id"] for q in p["questions"]} >= {"q-pages-alias"}
    assert new.saves == 0


def test_apply_bound_to_an_approved_plan_performs_exactly_the_plan(tmp_path):
    old, new = standard_sites()
    approved = approved_plan(tmp_path, old, new)
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, APPLY_ID, approved), {}))
    items = by_id(report)
    assert items["pages-102"]["status"] == "APPLIED" and new.records[("page", None, 102)]["description"]["value"] == "Reach us"
    ctl = report["controls"]["plan"]
    assert ctl["plan_run_id"] == PLAN_ID and ctl["reviewer"] == "Bob Reviewer" and ctl.get("rejected", 0) == 0


def test_a_source_change_after_approval_is_not_applied(tmp_path):
    old, new = standard_sites()
    approved = approved_plan(tmp_path, old, new)
    old.records[("page", None, 2)]["description"]["value"] = "Edited after the plan was approved"
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, APPLY_ID, approved), {}))
    item = by_id(report)["pages-102"]
    assert item["status"] == "REVIEW" and "Not in the approved plan" in item["message"]
    assert new.records[("page", None, 102)]["description"]["value"] == ""
    assert report["controls"]["plan"]["rejected"] >= 1


def test_questions_missing_from_the_approved_plan_are_not_asked(tmp_path):
    old, new = standard_sites()
    approved = approved_plan(tmp_path, old, new)
    approved["questions"] = [q for q in approved["questions"] if q["id"] != "q-pages-alias"]
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, APPLY_ID, approved), {"q-pages-alias": ("apply", None)}))
    assert "q-pages-alias" not in seen and "Not in the approved plan" in by_id(report)["q-pages-alias"]["message"]
    assert new.records[("page", None, 102)]["alias"]["value"] == "contact"


def test_approved_question_records_are_filtered_by_the_plan(tmp_path):
    old, new = standard_sites()
    approved = approved_plan(tmp_path, old, new)
    for q in approved["questions"]:
        if q["id"] == "q-pages-alias":
            q["records"][0]["proposed"] = "something-the-reviewer-never-saw"
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, APPLY_ID, approved), {"q-pages-alias": ("apply", None)}))
    assert new.records[("page", None, 102)]["alias"]["value"] == "contact"
    assert by_id(report)["q-pages-alias"]["status"] == "REVIEW"


# ---------------------------------------------------------------- 3. backup
def test_every_written_record_is_backed_up_in_full_before_the_write(tmp_path):
    old, new = standard_sites()
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path), {}))
    snap = json.loads((tmp_path / APPLY_ID / "backup" / "pages-102.json").read_text())
    assert snap["ref"] == {"do": "page", "table": None, "id": 102} and snap["fields"]["description"] == {"type": "textarea", "value": ""}
    assert snap["fields"]["alias"]["value"] == "contact" and "title" in snap["fields"]       # the whole form, not only the changed field
    assert report["controls"]["backup_files"] >= 1


def test_backup_confirmation_is_recorded_in_the_report(tmp_path):
    old, new = standard_sites()
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, backup_confirmed=True), {}))
    assert report["controls"]["backup_confirmed"] is True


# ---------------------------------------------------------------- 2. undo
def run_applied(tmp, **kw):
    old, new = standard_sites()
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp, UNDO_SRC, **kw), {"q-pages-alias": ("apply", None), "q-pages-searchable-new": ("apply", "yes")}))
    return old, new, report


def undo_for(new, tmp, **kw):
    async def factory(label, _url):
        return FakeDriver(new)

    return ConfigUndo(UNDO_SRC, "user", "pw", settings=SyncSettings(headless=True), runs_dir=tmp, driver_factory=factory, **kw)


def test_undo_restores_every_applied_value_and_only_once(tmp_path):
    old, new, report = run_applied(tmp_path)
    assert new.records[("page", None, 102)]["description"]["value"] == "Reach us" and undo_state(tmp_path, UNDO_SRC)["undoable"]
    undo_report = aio(undo_for(new, tmp_path).run())
    rec = new.records[("page", None, 102)]
    assert rec["description"]["value"] == "" and rec["alias"]["value"] == "contact" and rec["searchable"]["value"] == ""
    assert undo_report["kind"] == "configuration-undo" and undo_report["tiles"]["applied"] >= 3 and undo_report["tiles"]["problems"] == 0
    assert "restored and verified" in undo_report["verdict"]
    state = undo_state(tmp_path, UNDO_SRC)
    assert not state["undoable"] and "Already reverted" in state["reason"] and state["steps"] == 0 and state["restored"] == state["total"]
    with pytest.raises(ValueError):
        undo_for(new, tmp_path)


def test_a_revert_can_be_limited_to_the_chosen_changes_and_finished_later(tmp_path):
    old, new, report = run_applied(tmp_path)
    state = undo_state(tmp_path, UNDO_SRC)
    assert state["total"] >= 3 and all(c["fields"] and not c["restored"] for c in state["changes"])
    desc = next(c for c in state["changes"] if any(f["name"] == "description" for f in c["fields"]))
    aio(undo_for(new, tmp_path, steps=[desc["step"]]).run())
    rec = new.records[("page", None, 102)]
    assert rec["description"]["value"] == "" and rec["searchable"]["value"] == "yes"       # only the chosen change was reverted
    mid = undo_state(tmp_path, UNDO_SRC)
    assert mid["undoable"] and mid["restored"] == 1 and mid["steps"] == state["total"] - 1
    assert [c["restored"] for c in mid["changes"] if c["step"] == desc["step"]] == [True]
    with pytest.raises(ValueError):
        undo_for(new, tmp_path, steps=[desc["step"]])                                        # already reverted
    with pytest.raises(ValueError):
        undo_for(new, tmp_path, steps=[])
    aio(undo_for(new, tmp_path).run())                                                      # the rest, later
    assert new.records[("page", None, 102)]["searchable"]["value"] == "" and not undo_state(tmp_path, UNDO_SRC)["undoable"]


def test_a_preview_shows_what_would_be_restored_and_saves_nothing(tmp_path):
    old, new, report = run_applied(tmp_path)
    saves = new.saves
    preview = aio(undo_for(new, tmp_path, dry_run=True).run())
    assert new.saves == saves and new.records[("page", None, 102)]["description"]["value"] == "Reach us"
    assert preview["kind"] == "configuration-undo" and preview["preview"] is True and preview["verdict"].startswith("PREVIEW")
    assert preview["tiles"]["planned"] >= 3 and preview["tiles"]["applied"] == 0
    assert "plan" not in preview and not (tmp_path / preview["run_id"] / "plan.json").exists()
    state = undo_state(tmp_path, UNDO_SRC)
    assert state["undoable"] and state["restored"] == 0                                      # a preview reverts nothing


def test_a_change_left_alone_stays_available_for_a_later_revert(tmp_path):
    old, new, report = run_applied(tmp_path)
    new.records[("page", None, 102)]["description"]["value"] = "a colleague edited this afterwards"
    aio(undo_for(new, tmp_path).run())
    state = undo_state(tmp_path, UNDO_SRC)
    assert state["undoable"] and state["steps"] == 1 and state["restored"] == state["total"] - 1


def test_runs_that_changed_something_are_listed_with_what_is_left_to_revert(tmp_path):
    old, new, report = run_applied(tmp_path)
    aio(mk(old, new, "PLAN", tmp_path, PLAN_ID).run())
    listed = list_revertable(tmp_path)
    assert [r["run_id"] for r in listed] == [UNDO_SRC]                                       # the plan-only run changed nothing
    assert listed[0]["undoable"] and listed[0]["applied"] >= 3 and listed[0]["left"] == listed[0]["applied"] and listed[0]["market"] == "mme"
    aio(undo_for(new, tmp_path).run())
    after = list_revertable(tmp_path)[0]
    assert not after["undoable"] and after["left"] == 0 and after["restored"] == after["applied"] and after["undone_at"]


def test_undo_leaves_records_edited_since_the_run_alone(tmp_path):
    old, new, report = run_applied(tmp_path)
    new.records[("page", None, 102)]["description"]["value"] = "a colleague edited this afterwards"
    undo_report = aio(undo_for(new, tmp_path).run())
    assert new.records[("page", None, 102)]["description"]["value"] == "a colleague edited this afterwards"
    held = [i for i in undo_report["items"] if "NOT restored" in i["message"]]
    assert held and held[0]["status"] == "REVIEW" and "left alone" in undo_report["verdict"]
    assert new.records[("page", None, 102)]["alias"]["value"] == "contact"              # the untouched steps were restored


def test_a_plan_only_or_unknown_run_cannot_be_undone(tmp_path):
    old, new = standard_sites()
    aio(mk(old, new, "PLAN", tmp_path, PLAN_ID).run())
    assert "changed nothing" in undo_state(tmp_path, PLAN_ID)["reason"]
    assert undo_state(tmp_path, "cfg-20269999-999999")["reason"] == "Unknown run" and undo_state(tmp_path, "../x")["reason"] == "Unknown run"


# ---------------------------------------------------------------- 4. remembered decisions
def test_a_remembered_decision_is_reused_in_the_next_run(tmp_path):
    old, new = standard_sites()
    seen, _ = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, "cfg-20261201-000010"),
                        {"q-pages-alias": ("apply", None, "all"), "q-pages-searchable-new": ("skip", None)}))
    assert "q-pages-alias" in seen
    stored = json.loads((tmp_path / "decisions.json").read_text())["decisions"]
    assert [(d["key"], d["market"], d["decision"], d["by"]) for d in stored] == [("pages:alias:approval", None, "apply", "user")]
    old2, new2 = standard_sites()
    seen2, report2 = aio(drive(mk(old2, new2, "APPLY_AUTO", tmp_path, "cfg-20261201-000011"), {}))
    assert "q-pages-alias" not in seen2 and "q-pages-searchable-new" in seen2          # only the un-remembered question is asked
    item = by_id(report2)["q-pages-alias"]
    assert item["status"] == "APPLIED" and "stored decision" in item["message"] and new2.records[("page", None, 102)]["alias"]["value"] == "contact-us"


def test_remembered_decisions_can_be_switched_off(tmp_path):
    old, new = standard_sites()
    aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, "cfg-20261201-000010"), {"q-pages-alias": ("apply", None, "market")}))
    old2, new2 = standard_sites()
    seen, _ = aio(drive(mk(old2, new2, "APPLY_AUTO", tmp_path, "cfg-20261201-000011", use_decisions=False), {}))
    assert "q-pages-alias" in seen


def test_a_remembered_value_that_no_longer_fits_is_asked_again(tmp_path):
    old, new = standard_sites()
    aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, "cfg-20261201-000010"), {"q-pages-searchable-new": ("apply", "yes", "all")}))
    data = json.loads((tmp_path / "decisions.json").read_text())
    data["decisions"][0]["value"] = "no-longer-an-option"
    (tmp_path / "decisions.json").write_text(json.dumps(data))
    old2, new2 = standard_sites()
    seen, _ = aio(drive(mk(old2, new2, "APPLY_AUTO", tmp_path, "cfg-20261201-000011"), {}))
    assert "q-pages-searchable-new" in seen


# ---------------------------------------------------------------- 5. verification pass
def test_verification_pass_confirms_the_applied_changes(tmp_path):
    old, new = standard_sites()
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path), {}))
    v = by_id(report)["verification"]
    assert v["status"] == "ALREADY_OK" and "compare identical" in v["message"]


def test_verification_pass_is_skipped_for_plans_and_when_switched_off(tmp_path):
    old, new = standard_sites()
    assert "verification" not in by_id(aio(mk(old, new, "PLAN", tmp_path, PLAN_ID).run()))
    old2, new2 = standard_sites()
    seen, report = aio(drive(mk(old2, new2, "APPLY_AUTO", tmp_path, verify_pass=False), {}))
    assert "verification" not in by_id(report)


def test_verification_pass_detects_a_value_that_did_not_stay(tmp_path):
    old, new = standard_sites()
    sync = mk(old, new, "APPLY_AUTO", tmp_path)

    def revert(key):
        if sync.reporter.phase_name.startswith("Verification") and key == ("page", None, 102):
            new.records[key]["description"]["value"] = ""

    new.open_hook = revert
    seen, report = aio(drive(sync, {}))
    v = by_id(report)["verification"]
    assert v["status"] == "FAILED" and "pages-102" in v["details"]["remaining"] and report["tiles"]["problems"] >= 1


# ---------------------------------------------------------------- 6. public-side verification
def test_public_check_result_is_added_after_applying_only(tmp_path):
    calls = []

    async def checker(sync):
        calls.append(sync.run_id)
        return {"status": "REVIEW", "message": "Social links differ", "details": {"rows": [{"module": "Social network links", "old": 3, "new": 2, "status": "REVIEW", "note": "missing in new: x.com"}]}}

    old, new = standard_sites()
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, checker=checker), {}))
    item = by_id(report)["public-check"]
    assert calls == [APPLY_ID] and item["status"] == "REVIEW" and item["details"]["rows"][0]["note"] == "missing in new: x.com"
    old2, new2 = standard_sites()
    aio(mk(old2, new2, "PLAN", tmp_path, PLAN_ID, checker=checker).run())
    assert calls == [APPLY_ID]                                                       # never during a plan


def test_a_failing_public_check_does_not_fail_the_run(tmp_path):
    async def broken(sync):
        raise RuntimeError("sign-in page changed")

    old, new = standard_sites()
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, checker=broken), {}))
    item = by_id(report)["public-check"]
    assert item["status"] == "REVIEW" and "could not run" in item["message"] and report["tiles"]["applied"] >= 1


def test_public_check_helpers():
    def link(href, text="", region="content"):
        return {"href": href, "text": text, "region": region}

    old = {"links": [link("https://www.facebook.com/mazda", "", "header"), link("https://twitter.com/m", "", "header"), link("https://youtube.com/m", "", "header"),
                     link("https://portal.example/privacy.html", "Data Protection", "footer"), link("https://portal.example/press.html", "Press", "footer")]}
    new = {"links": [link("https://facebook.com/mazda", "", "header"), link("https://portal.example/privacy.html", "Data protection", "footer")]}
    assert social_hosts(old["links"]) == ["facebook.com", "twitter.com", "youtube.com"] and social_hosts(new["links"]) == ["facebook.com"]
    assert footer_texts(old["links"]) == ["Data Protection", "Press"]
    links = [link("https://portal.example/"), link("https://portal.example/home.html#top"), link("https://portal.example/home.html"), link("https://portal.example/a.pdf"),
             link("https://other.example/x.html"), link("mailto:a@b.c"), link("https://portal.example/logout.html"), link("https://portal.example/news.html.html"), link("https://portal.example/contact")]
    urls = internal_links(links, "https://portal.example/")
    assert urls == ["https://portal.example/home.html", "https://portal.example/news.html.html", "https://portal.example/contact"]
    sfx = suffix_problems(urls)
    assert sfx["doubled"] == ["https://portal.example/news.html.html"] and sfx["missing"] == ["https://portal.example/contact"]
    result = compare_public(old, new, {urls[0]: 200, urls[1]: 404, urls[2]: 200}, "https://portal.example/")
    rows = {r["module"]: r for r in result["details"]["rows"]}
    assert result["status"] == "REVIEW" and "twitter.com" in rows["Social network links"]["note"] and "Press" in rows["Footer links"]["note"]
    assert "404" in rows["Internal links that load"]["note"] and rows["'.html' URL suffix"]["status"] == "REVIEW"
    clean = compare_public(new, new, {"https://portal.example/home.html": 200}, "https://portal.example/")
    assert clean["status"] == "ALREADY_OK"


# ---------------------------------------------------------------- 7. SOP parameters
def test_approved_social_pages_replace_copying_the_old_module(tmp_path):
    parameters.save("mme", {"social_pages": ["Facebook", "Instagram"]}, tmp_path / "parameters.json")
    old, new = standard()
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, sections=("pages",)), {}))
    item = by_id(report)["social-icons"]
    assert item["status"] == "APPLIED" and new.records[("themes", "tl_module", 21)]["pages"]["value"] == "203,204"     # approved order, not the old 204,203


def test_unmappable_approved_social_page_changes_nothing(tmp_path):
    parameters.save("mme", {"social_pages": ["Facebook", "TikTok"]}, tmp_path / "parameters.json")
    old, new = standard()
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path), {}))
    item = by_id(report)["social-icons"]
    assert item["status"] == "REVIEW" and "TikTok" in item["message"] and new.records[("themes", "tl_module", 21)]["pages"]["value"] == ""


def test_open_questions_and_manual_steps_reflect_the_register(tmp_path):
    old, new = standard()
    items = by_id(aio(mk(old, new, "PLAN", tmp_path, PLAN_ID).run()))
    assert items["open-questions"]["status"] == "REVIEW" and "OPEN QUESTION" in items["hero-asset"]["instructions"]
    parameters.save("mme", {"hero_css_class": "hero-section", "translation_package": "//share/translations/v3", "role_sync_script": "sync 2.1", "role_sync_owner": "A. Owner",
                            "social_pages": ["Facebook"]}, tmp_path / "parameters.json")
    old2, new2 = standard()
    items = by_id(aio(mk(old2, new2, "PLAN", tmp_path, PLAN_ID).run()))
    assert items["open-questions"]["status"] == "ALREADY_OK"                          # all five SOP details are now confirmed
    assert "hero-section" in items["hero-asset"]["instructions"] and "sync 2.1" in items["role-sync"]["instructions"]


# ---------------------------------------------------------------- 8. account rights
PRIV = [{"do": "page", "label": "Site structure"}, {"do": "urgent", "label": "Urgent messages"}, {"do": "user", "label": "Users"},
        {"do": "maintenance", "label": "System maintenance"}]


def test_a_privileged_account_cannot_apply_by_default(tmp_path):
    old, new = standard_sites()
    new.nav = old.nav = PRIV
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path), {}))
    item = by_id(report)["account-rights"]
    assert item["status"] == "BLOCKED" and "Users" in item["message"] and report["verdict"].startswith("STOPPED")
    assert new.saves == 0 and report["controls"]["account"]["privileged"] is True


def test_a_privileged_account_may_plan_and_may_be_explicitly_allowed(tmp_path):
    old, new = standard_sites()
    new.nav = old.nav = PRIV
    plan_report = aio(mk(old, new, "PLAN", tmp_path, PLAN_ID).run())
    assert by_id(plan_report)["account-rights"]["status"] == "REVIEW" and plan_report["tiles"]["planned"] >= 1
    seen, report = aio(drive(mk(old, new, "APPLY_AUTO", tmp_path, allow_privileged_account=True), {}))
    assert report["tiles"]["applied"] >= 1 and by_id(report)["account-rights"]["status"] == "REVIEW"


def test_a_limited_account_is_confirmed(tmp_path):
    old, new = standard_sites()
    items = by_id(aio(mk(old, new, "PLAN", tmp_path, PLAN_ID).run()))
    assert items["account-rights"]["status"] == "ALREADY_OK"

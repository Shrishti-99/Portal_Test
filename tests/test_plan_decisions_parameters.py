import json
from datetime import datetime, timedelta

import pytest

from contao_config import decisions, parameters, plan
from contao_config.manifest import RecordRef


def change(cid="pages-102", target_id=102, fields=None):
    return {"id": cid, "sop": "4", "title": "Pages: Contact", "target": RecordRef(do="page", id=target_id),
            "fields": fields or {"description": "Reach us"}}


def question(qid="q-pages-alias", kind="approval", proposed="contact-us"):
    return {"id": qid, "kind": kind, "title": "Pages: alias", "field": {"name": "alias"},
            "records": [{"ref": RecordRef(do="page", id=102), "label": "Contact", "proposed": proposed}]}


def make_plan(tmp_path, run_id="cfg-1", operator="alice", changes=None, questions=None, **meta):
    base = {"run_id": run_id, "mode": "PLAN", "operator": operator, "old_portal_url": "https://o/", "new_portal_url": "https://n/",
            "sections": ["pages", "modules"]}
    base.update(meta)
    p = plan.build_plan(base, changes if changes is not None else [change()], questions if questions is not None else [question()])
    plan.save_plan(tmp_path / run_id, p)
    return p


# ---------------------------------------------------------------- plan review
def test_fingerprint_changes_when_a_value_changes_and_is_order_independent():
    a = plan.build_plan({}, [change("a1", 1), change("b1", 2)], [])["fingerprint"]
    assert a == plan.build_plan({}, [change("b1", 2), change("a1", 1)], [])["fingerprint"]
    assert a != plan.build_plan({}, [change("a1", 1, {"description": "other"}), change("b1", 2)], [])["fingerprint"]


def test_reviewer_must_be_a_different_person(tmp_path):
    make_plan(tmp_path)
    for reviewer, needle in (("Alice", "different person"), ("alice ", "different person"), ("x", "name"), ("", "name")):
        approval, error = plan.approve(tmp_path, "cfg-1", reviewer)
        assert approval is None and needle in error
    approval, error = plan.approve(tmp_path, "cfg-1", "Bob Reviewer")
    assert error is None and approval["reviewer"] == "Bob Reviewer" and approval["fingerprint"]
    again, _ = plan.approve(tmp_path, "cfg-1", "Carol")
    assert again["reviewer"] == "Bob Reviewer"          # an approved plan is not re-approved by someone else
    assert plan.approve(tmp_path, "cfg-999", "Bob")[1] == "Unknown plan (run a 'Plan only' run first)"


def test_only_a_matching_approved_fresh_plan_may_govern_an_apply(tmp_path):
    make_plan(tmp_path)
    args = (tmp_path, "cfg-1", "https://o/", "https://n/", ["pages"])
    assert "not been approved" in plan.approved_plan_for(*args)[1]
    plan.approve(tmp_path, "cfg-1", "Bob")
    ok, why = plan.approved_plan_for(*args)
    assert why is None and ok["approval"]["reviewer"] == "Bob"
    assert "different portals" in plan.approved_plan_for(tmp_path, "cfg-1", "https://o/", "https://other/", ["pages"])[1]
    assert "did not cover" in plan.approved_plan_for(tmp_path, "cfg-1", "https://o/", "https://n/", ["layouts"])[1]
    assert "does not exist" in plan.approved_plan_for(tmp_path, "cfg-2", "https://o/", "https://n/", ["pages"])[1]
    p = json.loads((tmp_path / "cfg-1" / "plan.json").read_text())
    p["created"] = (datetime.now() - timedelta(hours=80)).isoformat(timespec="seconds")
    (tmp_path / "cfg-1" / "plan.json").write_text(json.dumps(p))
    assert "older than 72 hours" in plan.approved_plan_for(*args)[1]


def test_editing_an_approved_plan_invalidates_the_approval(tmp_path):
    make_plan(tmp_path)
    plan.approve(tmp_path, "cfg-1", "Bob")
    p = json.loads((tmp_path / "cfg-1" / "plan.json").read_text())
    p["fingerprint"] = "tampered"
    (tmp_path / "cfg-1" / "plan.json").write_text(json.dumps(p))
    assert "not been approved" in plan.approved_plan_for(tmp_path, "cfg-1", "https://o/", "https://n/", ["pages"])[1]


def test_apply_may_only_do_what_the_plan_contains(tmp_path):
    p = make_plan(tmp_path)
    assert plan.allows_change(p, change())
    assert not plan.allows_change(p, change(fields={"description": "something else"}))     # value drifted
    assert not plan.allows_change(p, change(target_id=103))                                # other record
    assert not plan.allows_change(p, change("pages-999", 999))                             # unplanned change
    assert plan.allows_question_record(p, "q-pages-alias", "page/#102", "contact-us")
    assert not plan.allows_question_record(p, "q-pages-alias", "page/#102", "other-alias")
    assert not plan.allows_question_record(p, "q-pages-alias", "page/#103", "contact-us")
    assert not plan.allows_question_record(p, "q-unknown", "page/#102", None)


def test_new_field_questions_accept_any_operator_value_for_planned_records(tmp_path):
    p = make_plan(tmp_path, questions=[question("q-pages-searchable-new", "new-field", None)])
    assert plan.allows_question_record(p, "q-pages-searchable-new", "page/#102", None)
    assert not plan.allows_question_record(p, "q-pages-searchable-new", "page/#555", None)


def test_list_approved_plans(tmp_path):
    make_plan(tmp_path, "cfg-1")
    make_plan(tmp_path, "cfg-2")
    plan.approve(tmp_path, "cfg-2", "Bob")
    assert [x["run_id"] for x in plan.list_approved(tmp_path)] == ["cfg-2"]


# ---------------------------------------------------------------- stored decisions
def test_decisions_are_scoped_to_a_market_with_all_markets_as_fallback(tmp_path):
    path = tmp_path / "decisions.json"
    q = {"section": "pages", "field": {"name": "alias"}, "kind": "approval"}
    key = decisions.question_key(q)
    assert key == "pages:alias:approval" and decisions.find(key, "mmuk", path) is None
    decisions.remember(key, None, "apply", None, "alice", "Pages: alias", path)
    assert decisions.find(key, "mmuk", path)["decision"] == "apply"
    decisions.remember(key, "mmuk", "skip", None, "bob", "Pages: alias", path)
    assert decisions.find(key, "mmuk", path)["decision"] == "skip" and decisions.find(key, "mmhu", path)["decision"] == "apply"
    entry = decisions.find(key, "mmuk", path)
    assert decisions.delete(entry["id"], path) and decisions.find(key, "mmuk", path)["by"] == "alice"
    assert not decisions.delete("0000000000", path)
    with pytest.raises(ValueError):
        decisions.remember(key, None, "maybe", None, "x", "x", path)


def test_corrupt_decisions_file_is_ignored(tmp_path):
    path = tmp_path / "decisions.json"
    path.write_text("{not json")
    assert decisions.load(path) == []


# ---------------------------------------------------------------- SOP parameters
def test_parameters_resolve_per_market_and_validate(tmp_path):
    path = tmp_path / "p.json"
    assert parameters.resolve("mmuk", path) == {}
    data, errors = parameters.save("default", {"hero_css_class": "hero-section", "social_pages": "Facebook, Instagram ,"}, path)
    assert not errors and parameters.resolve("mmuk", path) == {"hero_css_class": "hero-section", "social_pages": ["Facebook", "Instagram"]}
    parameters.save("mmuk", {"social_pages": ["Facebook", "YouTube"], "role_sync_owner": "A. Owner"}, path)
    r = parameters.resolve("mmuk", path)
    assert r["social_pages"] == ["Facebook", "YouTube"] and r["hero_css_class"] == "hero-section" and parameters.resolve("mmhu", path)["social_pages"] == ["Facebook", "Instagram"]
    parameters.save("mmuk", {"social_pages": ""}, path)                       # empty clears the override
    assert parameters.resolve("mmuk", path)["social_pages"] == ["Facebook", "Instagram"]
    for bad in ({"nope": "x"}, {"hero_css_class": "bad<script>"}, {"hero_css_class": "x" * 200}, {"social_pages": ["a"] * 20}):
        assert parameters.save("default", bad, path)[1]
    assert parameters.save("../../etc", {"hero_css_class": "x"}, path)[1]


def test_open_questions_list_every_sop_detail():
    rows = parameters.open_questions({"hero_css_class": "hero"})
    assert {r["parameter"] for r in rows} == set(parameters.SCHEMA)
    assert [r["resolved"] for r in rows if r["parameter"] == "hero_css_class"] == [True]
    assert not any(r["resolved"] for r in rows if r["parameter"] != "hero_css_class")

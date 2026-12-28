import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config_api import build_router
from contao_config import decisions, plan
from contao_config.manifest import RecordRef
from core.jobs import JobManager

PLAN_ID = "cfg-20261201-000001"
BASE = {"old_portal_url": "https://portal.mazdaeur.com/mme/", "new_portal_url": "https://mme.portal.mazdaeur.com/",
        "username": "editor", "password": "secret"}


@pytest.fixture
def api(tmp_path):
    app = FastAPI()
    app.include_router(build_router(JobManager(), tmp_path.parent, runs_dir=tmp_path, decisions_path=tmp_path / "decisions.json",
                                    parameters_path=tmp_path / "parameters.json"))
    return TestClient(app), tmp_path


def make_plan(runs, operator="editor", run_id=PLAN_ID):
    p = plan.build_plan({"run_id": run_id, "mode": "PLAN", "operator": operator, "old_portal_url": BASE["old_portal_url"],
                         "new_portal_url": BASE["new_portal_url"], "sections": ["pages"]},
                        [{"id": "pages-1", "sop": "4", "title": "Pages: Home", "target": RecordRef(do="page", id=1), "fields": {"description": "x"}}], [])
    plan.save_plan(runs / run_id, p)
    return p


def post(client, **over):
    return client.post("/api/config/jobs", json={**BASE, **over})


# ---------------------------------------------------------------- starting a run is gated
def test_apply_needs_environment_backup_and_an_approved_plan(api):
    client, runs = api
    r = post(client, mode="APPLY_AUTO")
    assert r.status_code == 400 and "Confirm that the New Portal" in r.json()["detail"]
    r = post(client, mode="APPLY_AUTO", confirm_environment=True)
    assert r.status_code == 400 and "backup" in r.json()["detail"].lower()
    r = post(client, mode="APPLY_AUTO", confirm_environment=True, confirm_backup=True)
    assert r.status_code == 400 and "approved plan" in r.json()["detail"]
    r = post(client, mode="APPLY_ASK", confirm_environment=True, confirm_backup=True, plan_run_id=PLAN_ID)
    assert r.status_code == 400 and "does not exist" in r.json()["detail"]
    make_plan(runs)
    r = post(client, mode="APPLY_AUTO", confirm_environment=True, confirm_backup=True, plan_run_id=PLAN_ID)
    assert r.status_code == 400 and "not been approved" in r.json()["detail"]


def test_inputs_are_validated_before_anything_starts(api):
    client, _ = api
    assert post(client, mode="PLAN", old_portal_url="https://evil.example.com/").status_code == 400
    assert post(client, mode="PLAN", old_portal_url="http://portal.mazdaeur.com/mme/").status_code == 400
    assert post(client, mode="PLAN", sections=["pages", "nope"]).status_code == 400
    assert post(client, mode="PLAN", username=" ").status_code == 400
    assert post(client, mode="PLAN", max_changes=0).status_code == 422
    assert post(client, mode="NUKE").status_code == 422


# ---------------------------------------------------------------- plan review endpoints
def test_plan_review_endpoints(api):
    client, runs = api
    make_plan(runs, operator="editor")
    assert client.get("/api/config/plans").json() == []
    r = client.post(f"/api/config/runs/{PLAN_ID}/approve-plan", json={"reviewer": "Editor"})
    assert r.status_code == 400 and "different person" in r.json()["detail"]
    assert client.post(f"/api/config/runs/cfg-20269999-999999/approve-plan", json={"reviewer": "Bob Reviewer"}).status_code == 404
    assert client.post(f"/api/config/runs/{PLAN_ID}/approve-plan", json={"reviewer": "x"}).status_code == 422
    r = client.post(f"/api/config/runs/{PLAN_ID}/approve-plan", json={"reviewer": "Bob Reviewer"})
    assert r.status_code == 200 and r.json()["reviewer"] == "Bob Reviewer"
    listed = client.get("/api/config/plans").json()
    assert [p["run_id"] for p in listed] == [PLAN_ID] and listed[0]["reviewer"] == "Bob Reviewer" and listed[0]["changes"] == 1
    info = client.get(f"/api/config/runs/{PLAN_ID}/plan").json()
    assert info["plan"]["fingerprint"] == info["approval"]["fingerprint"]
    assert client.get("/api/config/runs/../../x/plan").status_code in (404, 405)


# ---------------------------------------------------------------- undo and backup endpoints
def test_undo_and_backup_endpoints(api):
    client, runs = api
    assert client.get("/api/config/runs/cfg-20261201-000009/undo").json()["undoable"] is False
    r = client.post("/api/config/runs/cfg-20261201-000009/undo", json={"username": "u", "password": "p", "confirm": True})
    assert r.status_code == 409 and r.json()["detail"] == "Unknown run"
    assert client.post("/api/config/runs/cfg-20261201-000009/undo", json={"username": "u", "password": "p", "confirm": False}).status_code == 400
    assert client.post("/api/config/runs/cfg-20261201-000009/undo", json={"username": "u", "password": "p", "dry_run": True}).status_code == 409   # a preview needs no confirmation
    assert client.get("/api/config/revertable").json() == []
    assert client.get("/api/config/runs/cfg-20261201-000009/backup.json").status_code == 404
    folder = runs / "cfg-20261201-000009" / "backup"
    folder.mkdir(parents=True)
    (folder / "pages-1.json").write_text(json.dumps({"step": "pages-1", "fields": {"title": {"type": "text", "value": "Home"}}}))
    r = client.get("/api/config/runs/cfg-20261201-000009/backup.json")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"] and r.json()["records"][0]["step"] == "pages-1"
    assert client.get("/api/config/runs/..%2Fx/backup.json").status_code == 404


# ---------------------------------------------------------------- decisions and parameters
def test_decisions_endpoints(api):
    client, runs = api
    assert client.get("/api/config/decisions").json() == []
    entry = decisions.remember("pages:alias:approval", None, "apply", None, "editor", "Pages: alias", runs / "decisions.json")
    assert [d["id"] for d in client.get("/api/config/decisions").json()] == [entry["id"]]
    assert client.delete("/api/config/decisions/not-an-id").status_code == 404
    assert client.delete(f"/api/config/decisions/{entry['id']}").status_code == 200
    assert client.get("/api/config/decisions").json() == []


def test_parameters_endpoints_validate_input(api):
    client, _ = api
    body = client.get("/api/config/parameters").json()
    assert "hero_css_class" in body["schema"] and body["values"]["default"] == {}
    r = client.put("/api/config/parameters", json={"scope": "mme", "values": {"social_pages": "Facebook, Instagram", "hero_css_class": "hero-section"}})
    assert r.status_code == 200 and r.json()["values"]["markets"]["mme"]["social_pages"] == ["Facebook", "Instagram"]
    assert client.put("/api/config/parameters", json={"scope": "default", "values": {"hero_css_class": "<script>"}}).status_code == 400
    assert client.put("/api/config/parameters", json={"scope": "default", "values": {"unknown": "x"}}).status_code == 400
    assert client.put("/api/config/parameters", json={"scope": "../etc", "values": {"hero_css_class": "x"}}).status_code == 400


# ---------------------------------------------------------------- export carries the controls
def test_html_export_shows_plan_backup_and_account_controls(api):
    client, runs = api
    run = runs / "cfg-20261201-000020"
    run.mkdir()
    report = {"run_id": "cfg-20261201-000020", "kind": "configuration", "mode": "APPLY_AUTO", "verdict": "done", "tiles": {}, "items": [
        {"id": "open-questions", "sop": "16", "title": "Open questions", "status": "REVIEW", "message": "m", "fields": [], "evidence": {},
         "details": {"parameter_rows": [{"label": "Hero CSS class", "owner": "Owner", "sop": "6.1", "resolved": False, "value": None}]}}],
        "controls": {"plan": {"plan_run_id": PLAN_ID, "reviewer": "Bob <b>", "approved_at": "t", "fingerprint": "abcdef0123456789"},
                     "backup_confirmed": True, "backup_files": 3, "account": {"privileged": False, "modules": []}}}
    (run / "report.json").write_text(json.dumps(report))
    html = client.get("/api/config/runs/cfg-20261201-000020/export.html").text
    assert "approved by Bob &lt;b&gt;" in html and "3 record backup(s)" in html and "Contao account: limited" in html
    assert "Open questions from the training recordings" in html and "OPEN" in html and "<b>" not in html.split("approved by")[1][:20]

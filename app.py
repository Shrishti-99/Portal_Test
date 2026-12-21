"""
FastAPI Server for Mazda Portal Regression Testing Agent
Web UI plus a small job API: a run is started in the background and the dashboard follows its live progress.
Listens on 127.0.0.1 only and rejects requests whose Host header is not a loopback name (DNS-rebinding guard).
"""

import os
import re
import socket
import sys
from pathlib import Path
from typing import List, Literal, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, SecretStr

BASE_DIR = Path(__file__).resolve().parent
sys.path.append(str(BASE_DIR))

from comparator import PortalComparator
from contao_config.manifest import validate_manifest
from contao_config.runner import CONFIG_RUNS_DIR, ConfigRunner
from contao_config.sop import example_manifest
from core import accepted as accepted_store
from core.config import RunSettings
from core.jobs import JobManager
from core.progress import ProgressReporter
from core.run_store import list_runs, load_report, new_run_id, run_dir
from core.security import validate_portal_url

app = FastAPI(
    title="Mazda Portal Comparison Agent",
    description="Automated comparative regression tester for Mazda Contao portals",
    version="2.0.0"
)
jobs = JobManager()
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
EVIDENCE_FILE = re.compile(r"^(pair|menu)\d+(_\d+)?_(old|new)\.(jpg|png)$")


def _host_name(header: str) -> str:
    header = (header or "").strip().lower()
    return header.split("]")[0] + "]" if header.startswith("[") else header.split(":")[0]


@app.middleware("http")
async def loopback_only(request: Request, call_next):
    if _host_name(request.headers.get("host", "")) not in LOOPBACK_HOSTS:
        return JSONResponse({"detail": "Host not allowed"}, status_code=403)
    return await call_next(request)


class ComparisonRequest(BaseModel):
    old_portal_url: Optional[str] = None
    new_portal_url: Optional[str] = None
    portal1_url: Optional[str] = None   # legacy aliases (portal1 = new, portal2 = old)
    portal2_url: Optional[str] = None
    username: str
    password: SecretStr
    languages: Optional[List[str]] = None
    test_mode: Literal["FULL", "QUICK", "INCREMENTAL", "TARGETED"] = "FULL"
    headless: bool = False              # foreground (visible) browser by default
    slow_mo_ms: int = Field(0, ge=0, le=2000)
    ignore_tls_errors: bool = False
    max_depth: int = Field(3, ge=1, le=6)
    max_pages: int = Field(40, ge=5, le=300)
    max_deep_pages: int = Field(30, ge=1, le=150)
    target_paths: List[str] = Field(default_factory=list)
    reuse_session: bool = False
    confirm_findings: bool = True


@app.get("/", response_class=HTMLResponse)
@app.head("/", response_class=HTMLResponse)
async def get_index():
    template_file = BASE_DIR / "templates" / "index.html"
    if not template_file.exists():
        raise HTTPException(status_code=404, detail="Template file not found")
    return HTMLResponse(
        content=template_file.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"}
    )


@app.post("/api/jobs")
async def start_job(req: ComparisonRequest):
    try:
        old_url = validate_portal_url(req.old_portal_url or req.portal2_url or "https://portal.mazdaeur.com/mme/", "Old Portal URL")
        new_url = validate_portal_url(req.new_portal_url or req.portal1_url or "https://mme.portal.mazdaeur.com/", "New Portal URL")
        settings = RunSettings(
            test_mode=req.test_mode, headless=req.headless, slow_mo_ms=req.slow_mo_ms, ignore_tls_errors=req.ignore_tls_errors,
            max_depth=req.max_depth, max_pages=req.max_pages, max_deep_pages=req.max_deep_pages,
            target_paths=req.target_paths, languages=req.languages or [], reuse_session=req.reuse_session,
            confirm_findings=req.confirm_findings)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not req.username.strip() or not req.password.get_secret_value():
        raise HTTPException(status_code=400, detail="Username and password are required")

    reporter = ProgressReporter(echo=True)
    comparator = PortalComparator(
        old_portal_url=old_url, new_portal_url=new_url, username=req.username.strip(),
        password=req.password.get_secret_value(), settings=settings, reporter=reporter, run_id=new_run_id())
    job = jobs.start(comparator, reporter)
    return {"job_id": job.id, "run_id": comparator.run_id}


@app.get("/api/jobs/{job_id}")
async def job_status(job_id: str, after: int = -1):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Unknown job")
    return job.public(after)


@app.get("/api/jobs/{job_id}/result")
async def job_result(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Unknown job")
    if job.status == "running":
        raise HTTPException(status_code=409, detail="Run is still in progress")
    if not job.report:
        raise HTTPException(status_code=422, detail=job.error or f"Run {job.status}")
    return JSONResponse(job.report, headers={"Cache-Control": "no-store"})


@app.post("/api/jobs/{job_id}/cancel")
async def job_cancel(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Unknown job")
    job.cancel()
    return {"status": "cancelling"}


@app.get("/api/runs")
async def runs():
    return list_runs()


@app.get("/api/runs/{run_id}")
async def run_report(run_id: str):
    report = load_report(run_id)
    if not report:
        raise HTTPException(status_code=404, detail="Unknown run")
    return report


@app.get("/api/runs/{run_id}/evidence/{filename}")
async def run_evidence(run_id: str, filename: str):
    if not EVIDENCE_FILE.match(filename):
        raise HTTPException(status_code=404, detail="Not found")
    try:
        path = run_dir(run_id) / "evidence" / filename
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path, media_type="image/jpeg" if path.suffix == ".jpg" else "image/png",
                        headers={"Cache-Control": "private, max-age=3600"})


class AcceptRequest(BaseModel):
    key: str = Field(min_length=3, max_length=600)
    title: str = Field("", max_length=300)
    note: str = Field("", max_length=500)


@app.get("/api/accepted")
async def get_accepted():
    return accepted_store.load_accepted()


@app.post("/api/accepted")
async def accept_difference(req: AcceptRequest):
    return accepted_store.accept(req.key, req.title, req.note)


@app.delete("/api/accepted")
async def revoke_difference(key: str):
    return accepted_store.revoke(key)


CONFIG_EVIDENCE_FILE = re.compile(r"^[a-z0-9_\-]+_(before_save|after|after_rollback)\.jpg$")
CONFIG_RUN_ID = re.compile(r"^cfg-[0-9\-]+$")


@app.get("/config", response_class=HTMLResponse)
async def config_page():
    page = BASE_DIR / "templates" / "config.html"
    return HTMLResponse(page.read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"})


class ManifestRequest(BaseModel):
    manifest: dict


class ConfigJobRequest(BaseModel):
    mode: Literal["INVENTORY", "PROPOSE", "APPLY_TEST"] = "PROPOSE"
    manifest: dict
    username: str = ""
    password: SecretStr = SecretStr("")
    headless: bool = False              # visible browser: the operator watches every step
    slow_mo_ms: int = Field(250, ge=0, le=2000)
    manual_login_seconds: int = Field(180, ge=10, le=900)


class DecisionRequest(BaseModel):
    decision: Literal["approve", "skip"]


class ApproveAllRequest(BaseModel):
    confirm: Literal[True]


def _validated_manifest(raw: dict):
    manifest, errors = validate_manifest(raw)
    if manifest:
        for label, url in (("Old backend URL", manifest.old_backend_url), ("New backend URL", manifest.new_backend_url)):
            try:
                validate_portal_url(url, label)
            except ValueError as e:
                errors.append(str(e))
    return manifest, errors


def _config_runner(job_id: str) -> ConfigRunner:
    job = jobs.get(job_id)
    if not job or not isinstance(job.comparator, ConfigRunner):
        raise HTTPException(status_code=404, detail="Unknown configuration job")
    return job.comparator


@app.get("/api/config/example")
async def config_example():
    return example_manifest()


@app.post("/api/config/validate")
async def config_validate(req: ManifestRequest):
    manifest, errors = _validated_manifest(req.manifest)
    return {"valid": not errors, "errors": errors,
            "summary": None if not manifest else {"market": manifest.market, "environment": manifest.environment,
                                                  "changes": len(manifest.changes),
                                                  "manual": sum(1 for c in manifest.changes if c.manual)}}


@app.post("/api/config/jobs")
async def start_config_job(req: ConfigJobRequest):
    manifest, errors = _validated_manifest(req.manifest)
    if errors:
        raise HTTPException(status_code=400, detail="Manifest is not valid: " + " | ".join(errors[:8]))
    try:
        runner = ConfigRunner(
            manifest, req.mode, req.username.strip(), req.password.get_secret_value(), reporter=ProgressReporter(echo=True),
            headless=req.headless, slow_mo_ms=req.slow_mo_ms, manual_login_seconds=req.manual_login_seconds)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    job = jobs.start(runner, runner.reporter)
    return {"job_id": job.id, "run_id": runner.run_id}


@app.get("/api/config/jobs/{job_id}/steps")
async def config_steps(job_id: str):
    return JSONResponse(_config_runner(job_id).steps_public(), headers={"Cache-Control": "no-store"})


@app.post("/api/config/jobs/{job_id}/steps/{step_id}/decision")
async def config_decision(job_id: str, step_id: str, req: DecisionRequest):
    if not _config_runner(job_id).decide(step_id, req.decision):
        raise HTTPException(status_code=409, detail="That step is not waiting for a decision")
    return {"status": req.decision}


@app.post("/api/config/jobs/{job_id}/approve-all")
async def config_approve_all(job_id: str, req: ApproveAllRequest):
    runner = _config_runner(job_id)
    if runner.mode != "APPLY_TEST":
        raise HTTPException(status_code=409, detail="Only APPLY_TEST runs can be approved")
    runner.approve_all_remaining()
    return {"status": "all remaining planned changes approved"}


@app.get("/api/config/runs/{run_id}/evidence/{filename}")
async def config_evidence(run_id: str, filename: str):
    if not CONFIG_RUN_ID.match(run_id) or not CONFIG_EVIDENCE_FILE.match(filename):
        raise HTTPException(status_code=404, detail="Not found")
    path = CONFIG_RUNS_DIR / run_id / "evidence" / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


def _free_port(start: int) -> int:
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("No free port found")


if __name__ == "__main__":
    port = _free_port(int(os.environ.get("PORT", 8110)))
    print(f"Starting Enterprise Portal Testing Agent on http://127.0.0.1:{port}", flush=True)
    uvicorn.run("app:app", host="127.0.0.1", port=port, reload=False)

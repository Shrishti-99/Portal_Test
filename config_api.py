"""HTTP API and page for the Portal Configuration agent (mounted by app.py)."""

import json
import re
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field, SecretStr

from contao_config.export import report_to_csv, report_to_html
from contao_config.runner import CONFIG_RUNS_DIR
from contao_config.sections import DEFAULT_SECTIONS
from contao_config.sync import ConfigSync, SyncSettings
from core.progress import ProgressReporter
from core.security import validate_portal_url

RUN_ID = re.compile(r"^cfg-[0-9\-]+$")
EVIDENCE_FILE = re.compile(r"^[a-z0-9_\-]+_(old|new|before_save|after|after_rollback)\.jpg$")
NO_CACHE = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"}


class ConfigJobRequest(BaseModel):
    old_portal_url: str
    new_portal_url: str
    username: str
    password: SecretStr
    mode: Literal["PLAN", "APPLY_AUTO", "APPLY_ASK"] = "APPLY_AUTO"
    confirm_environment: bool = False      # operator confirms the NEW portal may be configured (apply modes)
    headless: bool = False                 # visible browser by default: the operator watches every step
    slow_mo_ms: int = Field(250, ge=0, le=2000)
    ignore_tls_errors: bool = False
    old_backend_url: Optional[str] = None  # only needed when auto-detection fails
    new_backend_url: Optional[str] = None
    sections: List[str] = Field(default_factory=lambda: list(DEFAULT_SECTIONS))
    max_records: int = Field(60, ge=1, le=300)
    max_changes: int = Field(40, ge=1, le=200)


class DecisionRequest(BaseModel):
    decision: Literal["approve", "skip"]


class ApproveAllRequest(BaseModel):
    confirm: Literal[True]


class AnswerRequest(BaseModel):
    decision: Literal["apply", "skip"]
    value: Optional[str] = Field(None, max_length=2000)


def load_config_report(run_id: str, runs_dir: Path = CONFIG_RUNS_DIR) -> Optional[dict]:
    if not RUN_ID.match(run_id):
        return None
    try:
        return json.loads((runs_dir / run_id / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def build_router(jobs, base_dir: Path, runs_dir: Path = CONFIG_RUNS_DIR) -> APIRouter:
    router = APIRouter()

    def sync_for(job_id: str) -> ConfigSync:
        job = jobs.get(job_id)
        if not job or not isinstance(job.comparator, ConfigSync):
            raise HTTPException(status_code=404, detail="Unknown configuration job")
        return job.comparator

    @router.get("/config", response_class=HTMLResponse)
    async def config_page():
        return HTMLResponse((base_dir / "templates" / "config.html").read_text(encoding="utf-8"), headers=NO_CACHE)

    @router.post("/api/config/jobs")
    async def start_job(req: ConfigJobRequest):
        try:
            old_url = validate_portal_url(req.old_portal_url, "Old Portal URL")
            new_url = validate_portal_url(req.new_portal_url, "New Portal URL")
            old_be = validate_portal_url(req.old_backend_url, "Old backend URL") if req.old_backend_url else None
            new_be = validate_portal_url(req.new_backend_url, "New backend URL") if req.new_backend_url else None
            settings = SyncSettings(mode=req.mode, headless=req.headless, slow_mo_ms=req.slow_mo_ms,
                                    ignore_tls_errors=req.ignore_tls_errors, old_backend_url=old_be, new_backend_url=new_be,
                                    sections=req.sections, max_records=req.max_records, max_changes=req.max_changes)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if req.mode != "PLAN" and not req.confirm_environment:
            raise HTTPException(status_code=400, detail="Confirm that the New Portal is the environment you are allowed to configure "
                                                       "(or choose 'Plan only').")
        if not req.username.strip() or not req.password.get_secret_value():
            raise HTTPException(status_code=400, detail="Username and password are required")
        reporter = ProgressReporter(echo=True)
        sync = ConfigSync(old_url, new_url, req.username.strip(), req.password.get_secret_value(), settings=settings,
                          reporter=reporter, runs_dir=runs_dir)
        job = jobs.start(sync, reporter)
        return {"job_id": job.id, "run_id": sync.run_id}

    @router.get("/api/config/jobs/{job_id}/state")
    async def state(job_id: str):
        return JSONResponse(sync_for(job_id).state(), headers={"Cache-Control": "no-store"})

    @router.post("/api/config/jobs/{job_id}/steps/{step_id}/decision")
    async def decision(job_id: str, step_id: str, req: DecisionRequest):
        if not sync_for(job_id).decide(step_id, req.decision):
            raise HTTPException(status_code=409, detail="That step is not waiting for a decision")
        return {"status": req.decision}

    @router.post("/api/config/jobs/{job_id}/questions/{question_id}/answer")
    async def answer(job_id: str, question_id: str, req: AnswerRequest):
        error = sync_for(job_id).answer_question(question_id, req.decision, req.value)
        if error:
            raise HTTPException(status_code=409 if "not waiting" in error else 400, detail=error)
        return {"status": req.decision}

    @router.post("/api/config/jobs/{job_id}/approve-all")
    async def approve_all(job_id: str, req: ApproveAllRequest):
        sync = sync_for(job_id)
        if sync.mode == "PLAN":
            raise HTTPException(status_code=409, detail="A plan-only run never applies changes")
        sync.approve_all_remaining()
        return {"status": "all remaining planned changes approved"}

    @router.get("/api/config/runs/{run_id}/evidence/{filename}")
    async def evidence(run_id: str, filename: str):
        if not RUN_ID.match(run_id) or not EVIDENCE_FILE.match(filename):
            raise HTTPException(status_code=404, detail="Not found")
        path = runs_dir / run_id / "evidence" / filename
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Not found")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    @router.get("/api/config/runs/{run_id}/export.{fmt}")
    async def export(run_id: str, fmt: Literal["json", "csv", "html"]):
        report = load_config_report(run_id, runs_dir)
        if not report:
            raise HTTPException(status_code=404, detail="Unknown run")
        name = f"configuration-{run_id}"
        if fmt == "json":
            body, media = json.dumps(report, indent=2, ensure_ascii=False), "application/json"
        elif fmt == "csv":
            body, media = report_to_csv(report), "text/csv"
        else:
            body, media = report_to_html(report, runs_dir / run_id / "evidence"), "text/html"
        return Response(body, media_type=media + "; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"', "Cache-Control": "no-store",
                                 "X-Content-Type-Options": "nosniff"})

    return router

"""HTTP API and page for the Portal Configuration agent (mounted by app.py)."""

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field, SecretStr

from contao_config import decisions as decisions_store
from contao_config import parameters as parameters_store
from contao_config import plan as plan_store
from contao_config.export import report_to_csv, report_to_html
from contao_config.runner import CONFIG_RUNS_DIR
from contao_config.sections import DEFAULT_SECTIONS
from contao_config.sync import ConfigSync, SyncSettings
from contao_config.undo import ConfigUndo, list_revertable, undo_state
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
    mode: Literal["CHECK", "PLAN", "APPLY_AUTO", "APPLY_ASK"] = "APPLY_AUTO"
    confirm_environment: bool = False      # operator confirms the NEW portal may be configured (apply modes)
    confirm_backup: bool = False           # operator confirms a restore point of the new Contao exists (apply modes)
    require_plan: bool = True              # apply only what an approved plan contains
    plan_run_id: Optional[str] = None
    headless: bool = False                 # visible browser by default: the operator watches every step
    slow_mo_ms: int = Field(250, ge=0, le=2000)
    ignore_tls_errors: bool = False
    old_backend_url: Optional[str] = None  # only needed when auto-detection fails
    new_backend_url: Optional[str] = None
    sections: List[str] = Field(default_factory=lambda: list(DEFAULT_SECTIONS))
    max_records: int = Field(60, ge=1, le=300)
    max_changes: int = Field(40, ge=1, le=200)
    allow_privileged_account: bool = False
    use_decisions: bool = True
    verify_pass: bool = True
    public_check: bool = True


class UndoRequest(BaseModel):
    username: str
    password: SecretStr
    confirm: bool = False                  # required for a real revert; a preview changes nothing
    dry_run: bool = False                  # preview: read the current values and show what would be restored
    steps: Optional[List[str]] = None      # revert only these changes (default: everything not yet reverted)
    headless: bool = False
    slow_mo_ms: int = Field(250, ge=0, le=2000)
    ignore_tls_errors: bool = False
    allow_privileged_account: bool = False


class DecisionRequest(BaseModel):
    decision: Literal["approve", "skip"]


class ApproveAllRequest(BaseModel):
    confirm: Literal[True]


class AnswerRequest(BaseModel):
    decision: Literal["apply", "skip"]
    value: Optional[str] = Field(None, max_length=2000)
    remember: Literal["no", "market", "all"] = "no"


class ApprovePlanRequest(BaseModel):
    reviewer: str = Field(min_length=2, max_length=80)


class ParametersRequest(BaseModel):
    scope: str = "default"
    values: Dict[str, Any]


def load_config_report(run_id: str, runs_dir: Path = CONFIG_RUNS_DIR) -> Optional[dict]:
    if not RUN_ID.match(run_id):
        return None
    try:
        return json.loads((runs_dir / run_id / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def build_router(jobs, base_dir: Path, runs_dir: Path = CONFIG_RUNS_DIR, decisions_path: Optional[Path] = None,
                 parameters_path: Optional[Path] = None) -> APIRouter:
    router = APIRouter()
    decisions_file = decisions_path or decisions_store.DECISIONS_PATH
    parameters_file = parameters_path or parameters_store.PARAMETERS_PATH

    def sync_for(job_id: str) -> ConfigSync:
        job = jobs.get(job_id)
        if not job or not isinstance(job.comparator, ConfigSync):
            raise HTTPException(status_code=404, detail="Unknown configuration job")
        return job.comparator

    @router.get("/config", response_class=HTMLResponse)
    async def config_page():
        return HTMLResponse((base_dir / "templates" / "config.html").read_text(encoding="utf-8"), headers=NO_CACHE)

    # ---------------------------------------------------------------- runs
    @router.post("/api/config/jobs")
    async def start_job(req: ConfigJobRequest):
        try:
            old_url = validate_portal_url(req.old_portal_url, "Old Portal URL")
            new_url = validate_portal_url(req.new_portal_url, "New Portal URL")
            old_be = validate_portal_url(req.old_backend_url, "Old backend URL") if req.old_backend_url else None
            new_be = validate_portal_url(req.new_backend_url, "New backend URL") if req.new_backend_url else None
            settings = SyncSettings(mode=req.mode, headless=req.headless, slow_mo_ms=req.slow_mo_ms,
                                    ignore_tls_errors=req.ignore_tls_errors, old_backend_url=old_be, new_backend_url=new_be,
                                    sections=req.sections, max_records=req.max_records, max_changes=req.max_changes,
                                    allow_privileged_account=req.allow_privileged_account, use_decisions=req.use_decisions,
                                    verify_pass=req.verify_pass, public_check=req.public_check,
                                    backup_confirmed=req.confirm_backup)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not req.username.strip() or not req.password.get_secret_value():
            raise HTTPException(status_code=400, detail="Username and password are required")
        approved = None
        if req.mode in ("APPLY_AUTO", "APPLY_ASK"):
            if not req.confirm_environment:
                raise HTTPException(status_code=400, detail="Confirm that the New Portal is the environment you are allowed to configure "
                                                           "(or choose 'Plan only').")
            if not req.confirm_backup:
                raise HTTPException(status_code=400, detail="Confirm that a backup / restore point of the new Contao exists before applying changes.")
            if req.require_plan:
                if not req.plan_run_id:
                    raise HTTPException(status_code=400, detail="Select an approved plan: run 'Plan only', have a second person approve it, "
                                                               "then apply (or untick 'Require an approved plan').")
                approved, why = plan_store.approved_plan_for(runs_dir, req.plan_run_id, old_url, new_url, req.sections)
                if why:
                    raise HTTPException(status_code=400, detail=why)
        reporter = ProgressReporter(echo=True)
        sync = ConfigSync(old_url, new_url, req.username.strip(), req.password.get_secret_value(), settings=settings,
                          reporter=reporter, runs_dir=runs_dir, approved_plan=approved, decisions_path=decisions_file,
                          parameters_path=parameters_file)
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
        error = sync_for(job_id).answer_question(question_id, req.decision, req.value, req.remember)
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

    # ---------------------------------------------------------------- plan review (four eyes)
    @router.get("/api/config/plans")
    async def plans():
        return plan_store.list_approved(runs_dir)

    @router.get("/api/config/runs/{run_id}/plan")
    async def get_plan(run_id: str):
        plan = plan_store.load_plan(runs_dir, run_id)
        if not plan:
            raise HTTPException(status_code=404, detail="Unknown plan")
        return {"plan": plan, "approval": plan_store.load_approval(runs_dir, run_id)}

    @router.post("/api/config/runs/{run_id}/approve-plan")
    async def approve_plan(run_id: str, req: ApprovePlanRequest):
        approval, error = plan_store.approve(runs_dir, run_id, req.reviewer)
        if error:
            raise HTTPException(status_code=400 if "different person" in error or "name" in error else 404, detail=error)
        return approval

    # ---------------------------------------------------------------- revert and backup
    @router.get("/api/config/revertable")
    async def revertable(limit: int = 10):
        """The latest runs that changed the new Contao, with what can still be reverted."""
        return list_revertable(runs_dir, max(1, min(limit, 30)))

    @router.get("/api/config/runs/{run_id}/undo")
    async def undo_info(run_id: str):
        return undo_state(runs_dir, run_id)

    @router.post("/api/config/runs/{run_id}/undo")
    async def undo(run_id: str, req: UndoRequest):
        if not req.username.strip() or not req.password.get_secret_value():
            raise HTTPException(status_code=400, detail="Username and password are required")
        if not req.dry_run and not req.confirm:
            raise HTTPException(status_code=400, detail="Confirm the revert (or run a preview, which changes nothing).")
        settings = SyncSettings(mode="APPLY_AUTO", headless=req.headless, slow_mo_ms=req.slow_mo_ms,
                                ignore_tls_errors=req.ignore_tls_errors, allow_privileged_account=req.allow_privileged_account)
        try:
            reporter = ProgressReporter(echo=True)
            job_obj = ConfigUndo(run_id, req.username.strip(), req.password.get_secret_value(), settings=settings,
                                 reporter=reporter, runs_dir=runs_dir, steps=req.steps, dry_run=req.dry_run)
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))
        job = jobs.start(job_obj, reporter)
        return {"job_id": job.id, "run_id": job_obj.run_id}

    @router.get("/api/config/runs/{run_id}/backup.json")
    async def backup(run_id: str):
        if not RUN_ID.match(run_id):
            raise HTTPException(status_code=404, detail="Unknown run")
        folder = runs_dir / run_id / "backup"
        files = sorted(folder.glob("*.json")) if folder.exists() else []
        if not files:
            raise HTTPException(status_code=404, detail="This run wrote nothing, so it has no backup")
        records = []
        for f in files:
            try:
                records.append(json.loads(f.read_text(encoding="utf-8")))
            except ValueError:
                continue
        body = json.dumps({"run_id": run_id, "note": "Full-form copy of every record, taken immediately before the agent first wrote to it.",
                           "records": records}, indent=2, ensure_ascii=False)
        return Response(body, media_type="application/json; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="backup-{run_id}.json"', "Cache-Control": "no-store",
                                 "X-Content-Type-Options": "nosniff"})

    # ---------------------------------------------------------------- stored decisions and SOP parameters
    @router.get("/api/config/decisions")
    async def get_decisions():
        return decisions_store.load(decisions_file)

    @router.delete("/api/config/decisions/{decision_id}")
    async def delete_decision(decision_id: str):
        if not re.match(r"^[a-f0-9]{10}$", decision_id) or not decisions_store.delete(decision_id, decisions_file):
            raise HTTPException(status_code=404, detail="Unknown decision")
        return {"status": "deleted"}

    @router.get("/api/config/parameters")
    async def get_parameters():
        return {"schema": parameters_store.SCHEMA, "values": parameters_store.load(parameters_file)}

    @router.put("/api/config/parameters")
    async def put_parameters(req: ParametersRequest):
        data, errors = parameters_store.save(req.scope, req.values, parameters_file)
        if errors:
            raise HTTPException(status_code=400, detail=" | ".join(errors))
        return {"schema": parameters_store.SCHEMA, "values": data}

    # ---------------------------------------------------------------- evidence and exports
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

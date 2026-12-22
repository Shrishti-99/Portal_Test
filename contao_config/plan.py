"""
Plan review (four-eyes) for configuration runs.

A 'Plan only' run writes plan.json: every change and every question it would raise, with a fingerprint over the exact
target records and values. A reviewer other than the operator approves it (approval.json). An apply run bound to that plan
may only perform changes that appear in it; anything else (the record or its source changed since the plan) is not applied.
"""

import hashlib
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PLAN_FILE = "plan.json"
APPROVAL_FILE = "approval.json"
RUN_ID = re.compile(r"^cfg-[0-9\-]+$")
MAX_PLAN_AGE = timedelta(hours=72)


def _desired(spec: Any) -> str:
    return str(spec["value"]) if isinstance(spec, dict) else ("" if spec is None else str(spec))


def ref_key(ref: Any) -> str:
    return f"{ref.do}/{ref.table or ''}#{ref.id}"


def change_entry(change: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": change["id"], "sop": change["sop"], "title": change["title"], "target": ref_key(change["target"]),
            "fields": {name: _desired(spec) for name, spec in change["fields"].items()}}


def question_entry(q: Dict[str, Any]) -> Dict[str, Any]:
    approval = q["kind"] == "approval"
    return {"id": q["id"], "kind": q["kind"], "title": q["title"], "field": q["field"]["name"],
            "records": [{"target": ref_key(r["ref"]), "label": r["label"], "proposed": r.get("proposed") if approval else None}
                        for r in q["records"]]}


def fingerprint(changes: List[Dict[str, Any]], questions: List[Dict[str, Any]]) -> str:
    body = json.dumps({"changes": [[c["id"], c["target"], sorted(c["fields"].items())] for c in sorted(changes, key=lambda c: c["id"])],
                       "questions": [[q["id"], q["kind"], q["field"], sorted((r["target"], r["proposed"] or "") for r in q["records"])]
                                     for q in sorted(questions, key=lambda q: q["id"])]}, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def build_plan(meta: Dict[str, Any], changes: List[Dict[str, Any]], questions: List[Dict[str, Any]]) -> Dict[str, Any]:
    ch = [change_entry(c) for c in changes]
    qs = [question_entry(q) for q in questions]
    return {**meta, "created": datetime.now().isoformat(timespec="seconds"), "changes": ch, "questions": qs,
            "fingerprint": fingerprint(ch, qs)}


def _atomic_write(path: Path, data: Dict[str, Any]):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def save_plan(run_path: Path, plan: Dict[str, Any]):
    _atomic_write(run_path / PLAN_FILE, plan)


def _load(path: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_plan(runs_dir: Path, run_id: str) -> Optional[Dict[str, Any]]:
    return _load(runs_dir / run_id / PLAN_FILE) if RUN_ID.match(run_id or "") else None


def load_approval(runs_dir: Path, run_id: str) -> Optional[Dict[str, Any]]:
    return _load(runs_dir / run_id / APPROVAL_FILE) if RUN_ID.match(run_id or "") else None


def approve(runs_dir: Path, run_id: str, reviewer: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Records the reviewer's approval. The reviewer must be a different person than the operator who made the plan."""
    plan = load_plan(runs_dir, run_id)
    if not plan:
        return None, "Unknown plan (run a 'Plan only' run first)"
    reviewer = (reviewer or "").strip()
    if not 2 <= len(reviewer) <= 80 or any(ord(c) < 32 for c in reviewer):
        return None, "Enter the reviewer's name (2-80 characters)"
    if reviewer.lower() == (plan.get("operator") or "").strip().lower():
        return None, "The plan must be approved by a different person than the operator who created it"
    existing = load_approval(runs_dir, run_id)
    if existing and existing.get("fingerprint") == plan["fingerprint"]:
        return existing, None
    approval = {"plan_run_id": run_id, "reviewer": reviewer, "approved_at": datetime.now().isoformat(timespec="seconds"),
                "fingerprint": plan["fingerprint"]}
    _atomic_write(runs_dir / run_id / APPROVAL_FILE, approval)
    return approval, None


def approved_plan_for(runs_dir: Path, run_id: str, old_url: str, new_url: str, sections: List[str]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Returns the plan (with its approval attached) if it may govern an apply run for these portals, else (None, reason)."""
    plan, approval = load_plan(runs_dir, run_id), load_approval(runs_dir, run_id)
    if not plan:
        return None, "The selected plan does not exist"
    if plan.get("mode") != "PLAN":
        return None, "Only a 'Plan only' run can be used as an approved plan"
    if not approval or approval.get("fingerprint") != plan.get("fingerprint"):
        return None, "The selected plan has not been approved by a reviewer"
    if (plan.get("old_portal_url"), plan.get("new_portal_url")) != (old_url, new_url):
        return None, "The approved plan was made for different portals"
    if not set(sections) <= set(plan.get("sections", [])):
        return None, "The apply run selects sections that the approved plan did not cover"
    try:
        age = datetime.now() - datetime.fromisoformat(plan["created"])
    except (KeyError, ValueError):
        return None, "The approved plan has no creation time"
    if age > MAX_PLAN_AGE:
        return None, "The approved plan is older than 72 hours - plan again so it reflects the current state"
    return {**plan, "approval": approval}, None


def allows_change(plan: Dict[str, Any], change: Dict[str, Any]) -> bool:
    entry = change_entry(change)
    for c in plan.get("changes", []):
        if c["id"] == entry["id"] and c["target"] == entry["target"]:
            return all(c["fields"].get(n) == v for n, v in entry["fields"].items())
    return False


def find_question(plan: Dict[str, Any], qid: str) -> Optional[Dict[str, Any]]:
    return next((q for q in plan.get("questions", []) if q["id"] == qid), None)


def allows_question_record(plan: Dict[str, Any], qid: str, target: str, proposed: Optional[str]) -> bool:
    q = find_question(plan, qid)
    if not q:
        return False
    for r in q["records"]:
        if r["target"] == target:
            return q["kind"] == "new-field" or (r["proposed"] or "") == (proposed or "")
    return False


def list_approved(runs_dir: Path, limit: int = 20) -> List[Dict[str, Any]]:
    out = []
    if runs_dir.exists():
        for d in runs_dir.iterdir():
            if not RUN_ID.match(d.name):
                continue
            plan, approval = _load(d / PLAN_FILE), _load(d / APPROVAL_FILE)
            if plan and approval and approval.get("fingerprint") == plan.get("fingerprint"):
                out.append({"run_id": d.name, "reviewer": approval["reviewer"], "approved_at": approval["approved_at"],
                            "created": plan.get("created"), "old_portal_url": plan.get("old_portal_url"),
                            "new_portal_url": plan.get("new_portal_url"), "changes": len(plan.get("changes", [])),
                            "questions": len(plan.get("questions", [])), "sections": plan.get("sections", [])})
    return sorted(out, key=lambda p: p["created"] or "", reverse=True)[:limit]

"""Persists every run under runs/<run_id>/ and compares a run with the previous run of the same portal pair."""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
RUNS_DIR = BASE_DIR / "runs"
_SAFE_ID = re.compile(r"^[A-Za-z0-9_\-]+$")


def new_run_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def run_dir(run_id: str, runs_dir: Path = RUNS_DIR) -> Path:
    if not _SAFE_ID.match(run_id):
        raise ValueError("invalid run id")
    return runs_dir / run_id


def pair_key(old_url: str, new_url: str) -> str:
    return f"{old_url.rstrip('/').lower()}|{new_url.rstrip('/').lower()}"


def save_run(report: Dict[str, Any], runs_dir: Path = RUNS_DIR) -> Path:
    run_id = report["run_id"]
    target = run_dir(run_id, runs_dir)
    target.mkdir(parents=True, exist_ok=True)
    (target / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    summary = report.get("summary", {})
    meta = {
        "run_id": run_id, "generated_at": report.get("generated_at"),
        "old_portal": summary.get("old_portal_url"), "new_portal": summary.get("new_portal_url"),
        "pair": pair_key(summary.get("old_portal_url", ""), summary.get("new_portal_url", "")),
        "verdict": report.get("executive_summary", {}).get("production_readiness"),
        "test_mode": report.get("settings", {}).get("test_mode"),
        "defects": len(report.get("defect_register", [])),
    }
    (target / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return target


def list_runs(runs_dir: Path = RUNS_DIR) -> List[Dict[str, Any]]:
    out = []
    if runs_dir.exists():
        for meta_file in runs_dir.glob("*/meta.json"):
            try:
                out.append(json.loads(meta_file.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    return sorted(out, key=lambda m: m.get("run_id", ""), reverse=True)


def load_report(run_id: str, runs_dir: Path = RUNS_DIR) -> Optional[Dict[str, Any]]:
    try:
        return json.loads((run_dir(run_id, runs_dir) / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def previous_run(old_url: str, new_url: str, before_run_id: str, runs_dir: Path = RUNS_DIR) -> Optional[Dict[str, Any]]:
    key = pair_key(old_url, new_url)
    for meta in list_runs(runs_dir):
        if meta.get("pair") == key and meta.get("run_id", "") < before_run_id:
            return load_report(meta["run_id"], runs_dir)
    return None


def fingerprints(report: Dict[str, Any]) -> Dict[str, str]:
    return {d["fingerprint"]: d["title"] for d in report.get("defect_register", []) if d.get("fingerprint")}


def diff_runs(current: Dict[str, Any], previous: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not previous:
        return None
    cur, prev = fingerprints(current), fingerprints(previous)
    return {
        "previous_run_id": previous.get("run_id"),
        "new": [cur[k] for k in cur.keys() - prev.keys()],
        "resolved": [prev[k] for k in prev.keys() - cur.keys()],
        "persistent_count": len(cur.keys() & prev.keys()),
    }


def previous_problem_urls(previous: Optional[Dict[str, Any]]) -> List[str]:
    """Old-portal URLs that had defects last time (used by INCREMENTAL mode)."""
    if not previous:
        return []
    urls = {d.get("old_url") for d in previous.get("defect_register", []) if d.get("old_url", "").startswith("http")}
    return sorted(u for u in urls if u)

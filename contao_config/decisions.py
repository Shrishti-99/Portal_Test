"""
Stored operator decisions (config/decisions.json, versioned with the repository).

When the operator answers an approval / new-field question they may remember the answer for one market or for all markets;
later runs reuse it instead of asking again. A decision is keyed by section + field + question kind. A stored value that no
longer fits the current form (e.g. a select option that disappeared) is ignored and the question is asked again.
"""

import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DECISIONS_PATH = BASE_DIR / "config" / "decisions.json"
MAX_DECISIONS = 500


def question_key(q: Dict[str, Any]) -> str:
    return f"{q['section']}:{q['field']['name']}:{q['kind']}"


def load(path: Path = DECISIONS_PATH) -> List[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [d for d in data.get("decisions", []) if isinstance(d, dict) and d.get("key") and d.get("decision") in ("apply", "skip")]


def _write(decisions: List[Dict[str, Any]], path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"decisions": decisions}, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def find(key: str, market: Optional[str], path: Path = DECISIONS_PATH) -> Optional[Dict[str, Any]]:
    """The decision for this market, otherwise the one that applies to all markets."""
    items = [d for d in load(path) if d["key"] == key]
    return next((d for d in items if d.get("market") == market), None) or next((d for d in items if not d.get("market")), None)


def remember(key: str, scope_market: Optional[str], decision: str, value: Optional[str], by: str, label: str,
             path: Path = DECISIONS_PATH) -> Dict[str, Any]:
    if decision not in ("apply", "skip"):
        raise ValueError("decision must be apply or skip")
    items = [d for d in load(path) if not (d["key"] == key and d.get("market") == scope_market)]
    entry = {"id": uuid.uuid4().hex[:10], "key": key, "market": scope_market, "decision": decision,
             "value": None if value is None else str(value)[:2000], "label": label[:200], "by": (by or "operator")[:80],
             "at": datetime.now().isoformat(timespec="seconds")}
    items.append(entry)
    _write(items[-MAX_DECISIONS:], path)
    return entry


def delete(decision_id: str, path: Path = DECISIONS_PATH) -> bool:
    items = load(path)
    kept = [d for d in items if d.get("id") != decision_id]
    if len(kept) == len(items):
        return False
    _write(kept, path)
    return True

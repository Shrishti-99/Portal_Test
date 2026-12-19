"""
Differences the team has reviewed and accepted as expected (e.g. a deliberate redesign).
Stored by issue key in config/accepted_differences.json so they stay hidden in every later run and never block the gate.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
ACCEPTED_PATH = BASE_DIR / "config" / "accepted_differences.json"


def load_accepted(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    try:
        data = json.loads((path or ACCEPTED_PATH).read_text(encoding="utf-8"))
        return data.get("accepted", {}) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(accepted: Dict[str, Dict[str, Any]], path: Optional[Path] = None):
    target = path or ACCEPTED_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"accepted": accepted}, indent=2, ensure_ascii=False), encoding="utf-8")


def accept(key: str, title: str = "", note: str = "", path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    accepted = load_accepted(path)
    accepted[key] = {"title": title[:200], "note": note[:500], "accepted_at": datetime.now().isoformat(timespec="seconds")}
    _save(accepted, path)
    return accepted


def revoke(key: str, path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    accepted = load_accepted(path)
    accepted.pop(key, None)
    _save(accepted, path)
    return accepted

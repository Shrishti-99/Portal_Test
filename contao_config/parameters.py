"""
SOP parameters register (config/sop_parameters.json, versioned with the repository).

The SOP lists details the training recordings did not settle (hero CSS class, translation package, role-sync script, the
approved social networks per market). Each is an *open question* until a named owner supplies the value. Values can be set
for all markets or overridden per market. A resolved value unlocks automation where it can (social pages) and is shown in
the matching manual step; unresolved ones are listed in every report as open questions.
"""

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
PARAMETERS_PATH = BASE_DIR / "config" / "sop_parameters.json"

SCHEMA: Dict[str, Dict[str, Any]] = {
    "hero_css_class": {"label": "Hero section CSS class", "kind": "text", "max": 80, "pattern": r"^[A-Za-z0-9_\- ]+$",
                       "owner": "Configuration owner / theme developer", "sop": "6.1, 16.1",
                       "question": "Which CSS class must the hero content element carry in the active theme? (the recording transcribed it ambiguously)"},
    "social_pages": {"label": "Approved social pages, in display order", "kind": "list", "max": 12,
                     "owner": "Market business owner", "sop": "5.1, 16.2",
                     "question": "Which social networks (page titles of the new portal) are approved for this market, and in which order?"},
    "translation_package": {"label": "Translation package / location", "kind": "text", "max": 200, "pattern": None,
                            "owner": "Translation / localisation owner", "sop": "12, 16.4",
                            "question": "Where is the approved translation package for each language, and which upload procedure applies?"},
    "role_sync_script": {"label": "Role-sync script and version", "kind": "text", "max": 200, "pattern": None,
                         "owner": "MUM owner", "sop": "13, 16.3",
                         "question": "Which role-sync script/version (with dry-run and rollback) is approved for this environment?"},
    "role_sync_owner": {"label": "Role-sync approver", "kind": "text", "max": 120, "pattern": None,
                        "owner": "MUM owner", "sop": "13",
                        "question": "Who approves role synchronisation for this market?"},
}


def _empty() -> Dict[str, Any]:
    return {"default": {}, "markets": {}}


def load(path: Path = PARAMETERS_PATH) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    return {"default": dict(data.get("default", {})), "markets": {m: dict(v) for m, v in data.get("markets", {}).items()}}


def resolve(market: Optional[str], path: Path = PARAMETERS_PATH) -> Dict[str, Any]:
    data = load(path)
    merged = {k: v for k, v in data["default"].items() if k in SCHEMA and v}
    merged.update({k: v for k, v in data["markets"].get(market or "", {}).items() if k in SCHEMA and v})
    return merged


def _clean(name: str, raw: Any) -> Tuple[Any, Optional[str]]:
    spec = SCHEMA[name]
    if spec["kind"] == "list":
        items = [str(x).strip() for x in (raw if isinstance(raw, list) else str(raw or "").split(",")) if str(x).strip()]
        if len(items) > spec["max"] or any(len(i) > 80 or any(ord(c) < 32 for c in i) for i in items):
            return None, f"{spec['label']}: at most {spec['max']} entries of up to 80 characters"
        return items, None
    text = str(raw or "").strip()
    if len(text) > spec["max"] or any(ord(c) < 32 for c in text):
        return None, f"{spec['label']}: at most {spec['max']} characters, no control characters"
    if text and spec.get("pattern") and not re.match(spec["pattern"], text):
        return None, f"{spec['label']}: only letters, digits, '-', '_' and spaces are allowed"
    return text, None


def save(scope: str, values: Dict[str, Any], path: Path = PARAMETERS_PATH) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """scope: 'default' (all markets) or a market code. Empty values clear the setting."""
    if scope != "default" and not re.match(r"^[a-z0-9_\-]{2,20}$", scope or ""):
        return None, ["Scope must be 'default' or a market code"]
    errors, cleaned = [], {}
    for name, raw in values.items():
        if name not in SCHEMA:
            errors.append(f"Unknown parameter '{name}'")
            continue
        value, err = _clean(name, raw)
        if err:
            errors.append(err)
        else:
            cleaned[name] = value
    if errors:
        return None, errors
    data = load(path)
    target = data["default"] if scope == "default" else data["markets"].setdefault(scope, {})
    for name, value in cleaned.items():
        if value:
            target[name] = value
        else:
            target.pop(name, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return data, []


def open_questions(resolved: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{"parameter": n, "label": s["label"], "owner": s["owner"], "sop": s["sop"], "question": s["question"],
             "value": resolved.get(n), "resolved": bool(resolved.get(n))} for n, s in SCHEMA.items()]

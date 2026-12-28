"""
Revert of a configuration run: restores the fields the run changed to the value recorded before it was written.

Safety rules: only changes that were verified in the original run are reverted; a record whose current value no longer equals
what the run wrote (someone edited it afterwards) is left alone and reported; each restore goes through the supervised runner
(stale check, save, read-back, rollback). Nothing is deleted. You can revert everything or only the changes you pick, preview
a revert without saving anything, and come back later for what was not reverted (the run remembers what is already restored).
"""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from contao_config.driver import ContaoError, normalize
from contao_config.manifest import RecordRef
from contao_config.runner import CONFIG_RUNS_DIR
from contao_config.sync import ConfigSync, SyncSettings

UNDO_FILE = "undo.json"
RUN_ID = re.compile(r"^cfg-[0-9\-]+$")


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_applied_steps(run_path: Path) -> List[Dict[str, Any]]:
    """Verified steps of a run in the order they were applied: [{step, before, after}]."""
    steps: Dict[str, Dict[str, Any]] = {}
    try:
        lines = (run_path / "changelog.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if "step" in event and "event" in event:
            steps.setdefault(event["step"], {})[event["event"]] = event
    return [{"step": sid, "before": ev["before"], "after": ev["after"]} for sid, ev in steps.items()
            if "before" in ev and ev.get("after", {}).get("verified") and "rollback" not in ev]


def _restored_steps(marker: Optional[Dict[str, Any]], all_steps: List[str]) -> List[str]:
    """Steps already reverted. Markers written by older versions have no step list: they meant 'everything'."""
    if not marker:
        return []
    return list(marker.get("restored_steps", all_steps))


def _short(value: Any, limit: int = 90) -> str:
    text = normalize(value)
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def undo_state(runs_dir: Path, run_id: str) -> Dict[str, Any]:
    """What can still be reverted: {'undoable', 'reason', 'steps' (left to revert), 'total', 'restored', 'changes': [...]}."""
    none = {"undoable": False, "steps": 0, "total": 0, "restored": 0, "changes": []}
    if not RUN_ID.match(run_id or ""):
        return {**none, "reason": "Unknown run"}
    run_path = runs_dir / run_id
    report = _read_json(run_path / "report.json")
    if not report or report.get("kind") != "configuration":
        return {**none, "reason": "Unknown run"}
    if report.get("mode") not in ("APPLY_AUTO", "APPLY_ASK"):
        return {**none, "reason": "This run changed nothing"}
    applied = load_applied_steps(run_path)
    marker = _read_json(run_path / UNDO_FILE)
    done = set(_restored_steps(marker, [a["step"] for a in applied]))
    changes = [{"step": a["step"], "title": a["before"].get("title") or a["step"], "restored": a["step"] in done,
                "fields": [{"name": n, "now": _short(a["after"]["values"].get(n)), "restore_to": _short(v)} for n, v in a["before"]["values"].items()]}
               for a in applied]
    left = [c for c in changes if not c["restored"]]
    if not applied:
        reason = "This run applied no verified change"
    elif not left:
        reason = f"Already reverted on {marker.get('undone_at')} by {marker.get('by')}" if marker else "Already reverted"
    else:
        reason = ""
    return {"undoable": bool(left), "reason": reason, "steps": len(left), "total": len(applied), "restored": len(applied) - len(left),
            "undone_at": (marker or {}).get("undone_at"), "changes": changes}


def list_revertable(runs_dir: Path, limit: int = 10) -> List[Dict[str, Any]]:
    """The most recent runs that applied changes, newest first, with what can still be reverted."""
    out: List[Dict[str, Any]] = []
    if not runs_dir.exists():
        return out
    for folder in sorted((d for d in runs_dir.iterdir() if d.is_dir() and RUN_ID.match(d.name)), key=lambda d: d.name, reverse=True)[:80]:
        report = _read_json(folder / "report.json")
        if not report or report.get("kind") != "configuration" or report.get("mode") not in ("APPLY_AUTO", "APPLY_ASK"):
            continue
        state = undo_state(runs_dir, folder.name)
        if not state["total"]:
            continue
        out.append({"run_id": folder.name, "generated_at": report.get("generated_at"), "market": report.get("market"),
                    "new_portal_url": report.get("new_portal_url"), "operator": report.get("operator"), "verdict": report.get("verdict"),
                    "applied": state["total"], "restored": state["restored"], "left": state["steps"], "undoable": state["undoable"],
                    "undone_at": state.get("undone_at")})
        if len(out) >= limit:
            break
    return out


class ConfigUndo(ConfigSync):
    _builds_plan = False   # a revert preview is not a plan that can be approved

    def __init__(self, source_run_id: str, username: str, password: str, settings: Optional[SyncSettings] = None, reporter=None,
                 runs_dir: Path = CONFIG_RUNS_DIR, driver_factory=None, steps: Optional[List[str]] = None, dry_run: bool = False):
        state = undo_state(runs_dir, source_run_id)
        if not state["undoable"]:
            raise ValueError(state["reason"])
        left = [c["step"] for c in state["changes"] if not c["restored"]]
        if steps is not None:
            unknown = [s for s in steps if s not in left]
            if unknown or not steps:
                raise ValueError("Select at least one change that has not been reverted yet." if not steps else
                                 "These changes cannot be reverted (unknown or already reverted): " + ", ".join(unknown[:3]))
        report = _read_json(runs_dir / source_run_id / "report.json")
        settings = settings or SyncSettings()
        settings.mode, settings.verify_pass, settings.public_check = ("PLAN" if dry_run else "APPLY_AUTO"), False, False
        settings.max_changes = 200
        super().__init__(report["old_portal_url"], report["new_portal_url"], username, password, settings=settings, reporter=reporter,
                         runs_dir=runs_dir, driver_factory=driver_factory)
        self.source_run_id, self.source_report = source_run_id, report
        self._source_path = runs_dir / source_run_id
        self._selected = set(steps if steps is not None else left)
        self.dry_run = dry_run
        self._conflicts: List[str] = []
        self._sid_of: Dict[str, str] = {}

    async def _execute(self, browser):
        self._log(f"{'Previewing the revert of' if self.dry_run else 'Reverting'} run {self.source_run_id} on {self.new_portal_url}")
        self.old_backend = self.source_report["old_backend_url"]
        self._new, self.new_backend = await self._open(browser, "NEW portal (target)", "#c2185b", self.new_portal_url,
                                                       self.source_report["new_backend_url"])
        await self._check_account()
        self.reporter.phase("Reading current values (nothing is written yet)", 15)
        for entry in reversed(load_applied_steps(self._source_path)):
            if entry["step"] not in self._selected:
                continue
            self.reporter.check_cancelled()
            await self._plan_restore(entry)
        self.reporter.phase("Restoring" if not self.dry_run else "Preview", 40)
        await self._apply_changes()
        if not self.dry_run:
            self._write_marker()

    async def _plan_restore(self, entry: Dict[str, Any]):
        sid, before, after = entry["step"], entry["before"], entry["after"]
        title = f"Restore: {before.get('title') or sid}"[:160]
        sop = before.get("sop") or "14"
        ref = before.get("ref")
        if not ref:
            self._item(f"undo-{sid}"[:60], sop, title, "BLOCKED", "The changelog has no record reference (run made by an older version).")
            return
        target = RecordRef(do=ref["do"], table=ref.get("table"), id=ref["id"], label=title[:120])
        try:
            await self._announce(self._new, f"Reading {before.get('title') or sid}")
            await self._new.open_record(target)
            current = await self._new.read_values(sorted(after["values"]))
        except ContaoError as e:
            self._item(f"undo-{sid}"[:60], sop, title, "BLOCKED", str(e))
            return
        moved = [f"{n} (run wrote '{v}', now '{normalize(current[n].get('value'))}')" for n, v in after["values"].items()
                 if normalize(current[n].get("value")) != v]
        if moved:
            self._conflicts.append(sid)
            self._item(f"undo-{sid}"[:60], sop, title, "REVIEW",
                       "Changed after the run, so it is NOT restored (would overwrite a newer edit): " + "; ".join(moved)[:260],
                       target=self._ref(target))
            return
        widgets = before.get("widgets", {})
        fields = {n: ({"value": v, "widget": "hidden"} if widgets.get(n) == "hidden" else v) for n, v in before["values"].items()}
        change_id = f"undo-{sid}"[:60]
        self._sid_of[change_id] = sid
        self._changes.append({"id": change_id, "sop": sop, "title": title, "target": target, "fields": fields, "section": ""})

    def _write_marker(self):
        """Remembers which steps are restored, so the rest can be reverted later and nothing is restored twice."""
        restored = [self._sid_of[i["id"]] for i in self._merged() if i["status"] == "APPLIED" and i["id"] in self._sid_of]
        if not restored:
            return
        previous = _read_json(self._source_path / UNDO_FILE) or {}
        all_steps = [a["step"] for a in load_applied_steps(self._source_path)]
        before = _restored_steps(previous, all_steps) if previous else []
        history = list(previous.get("history", []))
        history.append({"at": datetime.now().isoformat(timespec="seconds"), "by": self.operator, "undo_run_id": self.run_id, "steps": restored})
        (self._source_path / UNDO_FILE).write_text(json.dumps({
            "undone_at": datetime.now().isoformat(timespec="seconds"), "by": self.operator, "undo_run_id": self.run_id,
            "restored_steps": sorted(set(before) | set(restored)), "not_restored": self._conflicts, "history": history}, indent=2), encoding="utf-8")

    def _finish(self, started: float) -> Dict[str, Any]:
        report = super()._finish(started)
        restored = report["tiles"]["applied"]
        report["kind"] = "configuration-undo"
        report["source_run_id"] = self.source_run_id
        report["preview"] = self.dry_run
        if not report["verdict"].startswith("STOPPED"):
            left_alone = f"; {len(self._conflicts)} left alone because they were edited afterwards" if self._conflicts else ""
            if self.dry_run:
                report["verdict"] = (f"PREVIEW - {report['tiles']['planned']} change(s) of run {self.source_run_id} can be reverted, "
                                     f"nothing was saved{left_alone}")
            else:
                report["verdict"] = f"{restored} change(s) of run {self.source_run_id} restored and verified{left_alone}"
        (self.run_path / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return report

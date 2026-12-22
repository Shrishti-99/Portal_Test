"""
Undo of a configuration run: restores every field the run changed to the value recorded before it was written.

Safety rules: only changes that were verified in the original run are undone; a record whose current value no longer equals
what the run wrote (someone edited it afterwards) is left alone and reported; each restore goes through the supervised runner
(stale check, save, read-back, rollback). Nothing is deleted. A run can be undone once.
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


def undo_state(runs_dir: Path, run_id: str) -> Dict[str, Any]:
    """Whether a run can be undone: {'undoable': bool, 'reason': str, 'steps': n}."""
    if not RUN_ID.match(run_id or ""):
        return {"undoable": False, "reason": "Unknown run", "steps": 0}
    run_path = runs_dir / run_id
    report = _read_json(run_path / "report.json")
    if not report or report.get("kind") != "configuration":
        return {"undoable": False, "reason": "Unknown run", "steps": 0}
    if report.get("mode") == "PLAN":
        return {"undoable": False, "reason": "A plan-only run changed nothing", "steps": 0}
    done = _read_json(run_path / UNDO_FILE)
    if done:
        return {"undoable": False, "reason": f"Already undone on {done.get('undone_at')} by {done.get('by')}", "steps": 0}
    steps = load_applied_steps(run_path)
    return {"undoable": bool(steps), "reason": "" if steps else "This run applied no verified change", "steps": len(steps)}


class ConfigUndo(ConfigSync):
    def __init__(self, source_run_id: str, username: str, password: str, settings: Optional[SyncSettings] = None, reporter=None,
                 runs_dir: Path = CONFIG_RUNS_DIR, driver_factory=None):
        state = undo_state(runs_dir, source_run_id)
        if not state["undoable"]:
            raise ValueError(state["reason"])
        report = _read_json(runs_dir / source_run_id / "report.json")
        settings = settings or SyncSettings()
        settings.mode, settings.verify_pass, settings.public_check = "APPLY_AUTO", False, False
        settings.max_changes = 200
        super().__init__(report["old_portal_url"], report["new_portal_url"], username, password, settings=settings, reporter=reporter,
                         runs_dir=runs_dir, driver_factory=driver_factory)
        self.source_run_id, self.source_report = source_run_id, report
        self._source_path = runs_dir / source_run_id
        self._conflicts: List[str] = []

    async def _execute(self, browser):
        self._log(f"Undoing run {self.source_run_id} on {self.new_portal_url}")
        self.old_backend = self.source_report["old_backend_url"]
        self._new, self.new_backend = await self._open(browser, "NEW portal (target)", "#c2185b", self.new_portal_url,
                                                       self.source_report["new_backend_url"])
        await self._check_account()
        self.reporter.phase("Reading current values (nothing is written yet)", 15)
        for entry in reversed(load_applied_steps(self._source_path)):
            self.reporter.check_cancelled()
            await self._plan_restore(entry)
        self.reporter.phase("Restoring", 40)
        await self._apply_changes()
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
                       "Changed after the run, so it was NOT restored (would overwrite a newer edit): " + "; ".join(moved)[:260],
                       target=self._ref(target))
            return
        widgets = before.get("widgets", {})
        fields = {n: ({"value": v, "widget": "hidden"} if widgets.get(n) == "hidden" else v) for n, v in before["values"].items()}
        self._changes.append({"id": f"undo-{sid}"[:60], "sop": sop, "title": title, "target": target, "fields": fields,
                              "section": ""})

    def _write_marker(self):
        failed = [i for i in self._merged() if i["status"] in ("FAILED", "BLOCKED")]
        restored = [i["id"] for i in self._merged() if i["status"] == "APPLIED"]
        if restored and not failed:
            (self._source_path / UNDO_FILE).write_text(json.dumps({
                "undone_at": datetime.now().isoformat(timespec="seconds"), "by": self.operator, "undo_run_id": self.run_id,
                "restored": restored, "not_restored": self._conflicts}, indent=2), encoding="utf-8")

    def _finish(self, started: float) -> Dict[str, Any]:
        report = super()._finish(started)
        restored = report["tiles"]["applied"]
        report["kind"] = "configuration-undo"
        report["source_run_id"] = self.source_run_id
        if not report["verdict"].startswith("STOPPED"):
            report["verdict"] = (f"{restored} change(s) of run {self.source_run_id} restored and verified"
                                 + (f"; {len(self._conflicts)} left alone because they were edited afterwards" if self._conflicts else ""))
        (self.run_path / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return report

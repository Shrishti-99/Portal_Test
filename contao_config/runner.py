"""
Supervised configuration runner (SOP 15.3).

Modes
  INVENTORY  read-only: inventory the configured list views on both portals and diff them.
  PROPOSE    inventory + read current values and build the change plan (before/after). Nothing is saved.
  APPLY_TEST apply the plan one bounded change at a time in the acceptance/test environment. Every change waits for
             a human decision, is saved, re-read and verified; a mismatch is rolled back and stops the run.
Production, role sync, deletions and publication changes are not possible from this agent.
"""

import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from playwright.async_api import async_playwright

from contao_config.driver import BackendDriver, ContaoError, StaleRecordError, normalize
from contao_config.manifest import Change, Manifest, ordered_changes
from core.foreground import announce, install_banner
from core.progress import ProgressReporter

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_RUNS_DIR = BASE_DIR / "config_runs"
MODES = ("INVENTORY", "PROPOSE", "APPLY_TEST")
TERMINAL_BAD = {"BLOCKED", "FAILED", "SKIPPED"}
APPROVAL_TIMEOUT_S = 1800
IGNORE_SIDE_EFFECTS = {"tstamp", "sorting", "REQUEST_TOKEN"}


def _show(value: Any, limit: int = 300) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[:limit] + "..."


class ConfigRunner:
    def __init__(
        self, manifest: Manifest, mode: str, username: str, password: str, reporter: Optional[ProgressReporter] = None,
        run_id: Optional[str] = None, headless: bool = False, slow_mo_ms: int = 250, manual_login_seconds: int = 180,
        runs_dir: Path = CONFIG_RUNS_DIR, driver_factory: Optional[Callable[[str, str], Awaitable[Any]]] = None,
    ):
        mode = (mode or "").upper()
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        if mode == "APPLY_TEST" and not (manifest.ticket and manifest.approver):
            raise ValueError("APPLY_TEST needs ticket and approver in the manifest (SOP 2/15.1)")
        self.manifest, self.mode = manifest, mode
        self._username, self._password = username, password   # never logged or stored
        self.reporter = reporter or ProgressReporter()
        self.run_id = run_id or "cfg-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        self.headless, self.slow_mo_ms, self.manual_login_seconds = headless, slow_mo_ms, manual_login_seconds
        self.run_path = runs_dir / self.run_id
        self.driver_factory = driver_factory   # tests inject an in-memory backend instead of a browser
        self.steps: Dict[str, Dict[str, Any]] = {}
        self.order: List[Change] = ordered_changes(manifest)
        self.inventory: List[Dict[str, Any]] = []
        self.verdict = "NOT STARTED"
        self.pending_approval: Optional[str] = None
        self._events: Dict[str, asyncio.Event] = {}
        self._decisions: Dict[str, str] = {}
        self._approve_all = False
        self._old: Optional[BackendDriver] = None
        self._new: Optional[BackendDriver] = None
        self._stopped_by: Optional[str] = None
        for c in self.order:
            self.steps[c.id] = {
                "id": c.id, "sop": c.sop, "title": c.title, "kind": "manual" if c.manual else "edit",
                "status": "PENDING", "message": "", "instructions": c.instructions,
                "target": self._ref_text(c.target), "source": self._ref_text(c.source),
                "fields": [], "compare": [], "evidence": {}, "depends_on": list(c.depends_on),
            }

    # ------------------------------------------------------------------ public state
    @staticmethod
    def _ref_text(ref) -> str:
        return "" if not ref else f"{ref.do}{'/' + ref.table if ref.table else ''} #{ref.id}" + (f" ({ref.label})" if ref.label else "")

    def steps_public(self) -> Dict[str, Any]:
        def clean(step: Dict[str, Any]) -> Dict[str, Any]:
            out = dict(step)
            out["fields"] = [{k: v for k, v in f.items() if not k.startswith("_")} for f in step["fields"]]
            return out
        return {
            "run_id": self.run_id, "mode": self.mode, "verdict": self.verdict, "pending_approval": self.pending_approval,
            "approve_all": self._approve_all, "steps": [clean(self.steps[c.id]) for c in self.order], "inventory": self.inventory,
        }

    def decide(self, step_id: str, decision: str) -> bool:
        """Human decision for a step awaiting approval: 'approve' or 'skip'. Returns False if nothing is waiting."""
        if decision not in ("approve", "skip") or self.pending_approval != step_id:
            return False
        self._decisions[step_id] = decision
        self._events[step_id].set()
        return True

    def approve_all_remaining(self):
        """Explicit change-set approval for every remaining planned change (the operator pressed the button)."""
        self._approve_all = True
        if self.pending_approval:
            self.decide(self.pending_approval, "approve")

    # ------------------------------------------------------------------ helpers
    def _log(self, message: str, level: str = "info"):
        self.reporter.log(message, level)

    def _set(self, step_id: str, status: str, message: str = ""):
        self.steps[step_id]["status"] = status
        if message:
            self.steps[step_id]["message"] = message

    async def _announce(self, driver: Optional[BackendDriver], text: str):
        if driver and not self.headless and getattr(driver, "page", None) is not None:
            await announce(driver.page, text)

    def _changelog(self, entry: Dict[str, Any]):
        """Append-only change log (immutable before-state, SOP 15.4)."""
        self.run_path.mkdir(parents=True, exist_ok=True)
        entry = {"time": datetime.now().isoformat(timespec="seconds"), **entry}
        with (self.run_path / "changelog.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    async def _shot(self, driver: BackendDriver, step_id: str, tag: str):
        path = self.run_path / "evidence"
        path.mkdir(parents=True, exist_ok=True)
        name = f"{step_id}_{tag}.jpg"
        await driver.screenshot(str(path / name))
        self.steps[step_id]["evidence"][tag] = name

    # ------------------------------------------------------------------ run
    async def run_full_comparison(self) -> Dict[str, Any]:  # name used by the shared job manager
        return await self.run()

    async def run(self) -> Dict[str, Any]:
        started = time.time()
        self.reporter.phase("Preflight", 2)
        try:
            if self.driver_factory:
                await self._execute(None)
            else:
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch(headless=self.headless, slow_mo=self.slow_mo_ms)
                    try:
                        await self._execute(browser)
                    finally:
                        await browser.close()
        except asyncio.CancelledError:
            self.verdict = "CANCELLED - no change is in progress; applied changes are listed in the report"
            self._log("Run cancelled by the operator.", "warn")
        except ContaoError as e:
            self.verdict = f"STOPPED - {e}"
            self._log(str(e), "error")
        return self._finish(started)

    async def _new_driver(self, browser, label: str, color: str, url: str):
        if self.driver_factory:
            driver = await self.driver_factory(label, url)
        else:
            ctx = await browser.new_context(viewport={"width": 1400, "height": 900})
            if not self.headless:
                await install_banner(ctx, label, color)
            driver = BackendDriver(await ctx.new_page(), url, interactive=not self.headless)
        how = await driver.login(self._username, self._password, self.manual_login_seconds,
                                 log=lambda m: self._log(f"[{label}] {m}", "warn"))
        self._log(f"[{label}] signed in ({how}) at {url}")
        return driver

    async def _execute(self, browser):
        m = self.manifest
        needs_old = bool(m.inventory_views) or any(c.source for c in self.order)
        self._log(f"Mode {self.mode} | market {m.market} | environment {m.environment} | ticket {m.ticket or '-'}")
        self._new = await self._new_driver(browser, "NEW portal (target)", "#c2185b", m.new_backend_url)
        if needs_old:
            self._old = await self._new_driver(browser, "OLD portal (read-only source)", "#546e7a", m.old_backend_url)
        self.reporter.check_cancelled()

        if m.inventory_views:
            self.reporter.phase("Inventory (read-only)", 15)
            await self._inventory()
        if self.mode == "INVENTORY":
            self.verdict = "INVENTORY COMPLETE - read-only, no change plan produced"
            for c in self.order:
                self._set(c.id, "NOT_RUN", "Inventory mode does not plan changes")
            return

        self.reporter.phase("Plan (read current values)", 35)
        await self._plan()
        planned = [s for s in self.steps.values() if s["status"] == "PLANNED"]
        if self.mode == "PROPOSE":
            self.verdict = (f"PLAN READY - {len(planned)} change(s) proposed, nothing saved" if planned
                            else "NO CHANGES PROPOSED - see step statuses")
            return

        self.reporter.phase("Apply (supervised)", 55)
        await self._apply()

    # ------------------------------------------------------------------ inventory
    async def _inventory(self):
        for view in self.manifest.inventory_views:
            self.reporter.check_cancelled()
            await self._announce(self._old, f"Inventory: {view.name}")
            try:
                old = await self._old.list_records(view.do, view.table, view.id)
                await self._announce(self._new, f"Inventory: {view.name}")
                new = await self._new.list_records(view.do, view.table, view.id)
            except ContaoError as e:
                self.inventory.append({"view": view.name, "error": str(e)})
                self._log(f"Inventory '{view.name}' failed: {e}", "error")
                continue
            old_labels, new_labels = [r["label"] for r in old], [r["label"] for r in new]
            dup = sorted({l for labels in (old_labels, new_labels) for l in labels if l and labels.count(l) > 1})
            self.inventory.append({
                "view": view.name,
                "old_count": len(old), "new_count": len(new),
                "matched": sorted(set(old_labels) & set(new_labels)),
                "missing_in_new": sorted(set(old_labels) - set(new_labels)),
                "extra_in_new": sorted(set(new_labels) - set(old_labels)),
                "ambiguous_labels": dup,   # same label more than once: never auto-mapped (SOP 15.2)
                "old_records": old, "new_records": new,
            })
            self._log(f"Inventory '{view.name}': old {len(old)} / new {len(new)} record(s), "
                      f"{len(set(old_labels) - set(new_labels))} missing in new.")

    # ------------------------------------------------------------------ plan
    async def _read_source(self, c: Change) -> Dict[str, Dict[str, Any]]:
        names = {spec["from_source"] for spec in c.fields.values() if isinstance(spec, dict) and "from_source" in spec}
        names |= set(c.compare.values())
        if not names:
            return {}
        await self._announce(self._old, f"Reading source for step {c.sop}: {c.title}")
        await self._old.open_record(c.source)
        return await self._old.read_values(sorted(names))

    async def _plan(self):
        for c in self.order:
            self.reporter.check_cancelled()
            step = self.steps[c.id]
            if c.manual:
                self._set(c.id, "MANUAL", "Human step - the agent never executes this")
                continue
            blocked_by = [d for d in c.depends_on if self.steps[d]["status"] in TERMINAL_BAD]
            if blocked_by:
                self._set(c.id, "BLOCKED", f"Depends on {', '.join(blocked_by)} which is not usable")
                continue
            self._set(c.id, "PLANNING")
            try:
                source = await self._read_source(c) if c.source else {}
                await self._announce(self._new, f"Step {c.sop}: reading {c.title}")
                await self._new.open_record(c.target)
                names = sorted(set(c.fields) | set(c.compare))
                current = await self._new.read_values(names)
            except ContaoError as e:
                self._set(c.id, "BLOCKED", str(e))
                self._log(f"Step {c.sop} blocked: {e}", "error")
                continue

            problems, changes = [], 0
            for name, spec in c.fields.items():
                info = current[name]
                if not info.get("found"):
                    problems.append(f"control '{name}' not found ({info.get('reason')})")
                    step["fields"].append({"name": name, "before": None, "desired": None, "status": "MISSING_CONTROL"})
                    continue
                widget = None
                if isinstance(spec, dict) and "from_source" in spec:
                    src = source.get(spec["from_source"], {})
                    if not src.get("found"):
                        problems.append(f"source field '{spec['from_source']}' not found on the old portal")
                        step["fields"].append({"name": name, "before": normalize(info["value"]), "desired": None, "status": "MISSING_SOURCE"})
                        continue
                    desired = normalize(src["value"])
                elif isinstance(spec, dict):
                    desired, widget = normalize(spec["value"]), spec["widget"]
                else:
                    desired = normalize(spec)
                before = normalize(info["value"])
                state = "OK" if before == desired else "CHANGE"
                changes += state == "CHANGE"
                step["fields"].append({"name": name, "type": info["type"], "before": _show(before), "desired": _show(desired),
                                       "status": state, "_widget": widget, "_desired": desired, "_before": before})
            review = False
            for tf, sf in c.compare.items():
                new_v, old_v = current[tf], source.get(sf, {})
                if not new_v.get("found") or not old_v.get("found"):
                    problems.append(f"compare field '{tf}'/'{sf}' not found")
                    continue
                match = normalize(new_v["value"]) == normalize(old_v["value"])
                review |= not match
                step["compare"].append({"field": tf, "source_field": sf, "new": _show(normalize(new_v["value"])),
                                        "old": _show(normalize(old_v["value"])), "match": match})
            if problems:
                self._set(c.id, "BLOCKED", "; ".join(problems))
                self._log(f"Step {c.sop} blocked: {step['message']}", "error")
            elif changes:
                self._set(c.id, "PLANNED", f"{changes} field(s) to change")
                self._log(f"Step {c.sop} planned: {c.title} ({changes} field(s))")
            elif review:
                self._set(c.id, "REVIEW", "Values differ from the old portal in compare-only fields - human decision needed")
            else:
                self._set(c.id, "ALREADY_OK", "Target already has the desired values")
                self._log(f"Step {c.sop} already correct: {c.title}")

    # ------------------------------------------------------------------ apply
    async def _wait_decision(self, step_id: str) -> str:
        if self._approve_all:
            return "approve"
        self._events[step_id] = asyncio.Event()
        self.pending_approval = step_id
        self._set(step_id, "AWAITING_APPROVAL", "Waiting for your decision in the dashboard")
        self._log(f"Step {self.steps[step_id]['sop']} awaits approval: {self.steps[step_id]['title']}", "warn")
        waited = 0.0
        try:
            while not self._events[step_id].is_set():
                self.reporter.check_cancelled()
                try:
                    await asyncio.wait_for(self._events[step_id].wait(), 0.5)
                except asyncio.TimeoutError:
                    waited += 0.5
                    if waited > APPROVAL_TIMEOUT_S:
                        return "timeout"
            return self._decisions.get(step_id, "skip")
        finally:
            self.pending_approval = None

    async def _apply(self):
        for c in self.order:
            self.reporter.check_cancelled()
            step = self.steps[c.id]
            if step["status"] != "PLANNED":
                continue
            blocked_by = [d for d in c.depends_on if self.steps[d]["status"] in TERMINAL_BAD]
            if blocked_by:
                self._set(c.id, "BLOCKED", f"Depends on {', '.join(blocked_by)} which was not applied")
                continue
            if self._stopped_by:
                self._set(c.id, "BLOCKED", f"Not run - automation stopped after {self._stopped_by} failed")
                continue
            await self._announce(self._new, f"Step {c.sop}: awaiting your approval - {c.title}")
            await self._new.open_record(c.target)
            for f in step["fields"]:
                if f["status"] == "CHANGE":
                    await self._new.highlight(f["name"])
            decision = await self._wait_decision(c.id)
            if decision != "approve":
                self._set(c.id, "SKIPPED", "Skipped by the operator" if decision == "skip" else "Approval timed out")
                continue
            # A change in flight is never interrupted halfway: a cancel waits until it is saved and verified.
            task = asyncio.ensure_future(self._apply_one(c))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await asyncio.wait({task})
                raise
            if step["status"] == "FAILED":
                self._stopped_by = c.id
        applied = [s for s in self.steps.values() if s["status"] == "APPLIED"]
        failed = [s for s in self.steps.values() if s["status"] == "FAILED"]
        manual = [s for s in self.steps.values() if s["status"] == "MANUAL"]
        if failed:
            self.verdict = f"STOPPED - step {failed[0]['sop']} failed verification and was rolled back; later steps were not run"
        elif manual:
            self.verdict = f"{len(applied)} change(s) applied and verified; {len(manual)} manual step(s) still need a human (not claimed complete)"
        else:
            self.verdict = f"{len(applied)} change(s) applied and verified by read-back"

    async def _apply_one(self, c: Change):
        step, drv = self.steps[c.id], self._new
        edits = [f for f in step["fields"] if f["status"] == "CHANGE"]
        self._set(c.id, "APPLYING")
        self._log(f"Applying step {c.sop}: {c.title}")
        before_state = {f["name"]: f["_before"] for f in edits}
        self._changelog({"step": c.id, "sop": c.sop, "title": c.title, "target": step["target"], "event": "before", "values": before_state,
                         "ref": {"do": c.target.do, "table": c.target.table, "id": c.target.id},
                         "widgets": {f["name"]: f["_widget"] for f in edits},
                         "ticket": self.manifest.ticket, "approver": self.manifest.approver})
        try:
            await drv.open_record(c.target)
            current = await drv.read_values([f["name"] for f in edits])
            moved = [f"{f['name']} (planned from '{_show(f['_before'])}', now '{_show(normalize(current[f['name']].get('value')))}')"
                     for f in edits if normalize(current[f["name"]].get("value")) != f["_before"]]
            if moved:
                raise StaleRecordError("The record changed after the plan was made, so nothing was written: " + "; ".join(moved)[:300])
            form_before = await self._form_state(drv)
            self._save_backup(c, step, form_before)
            snap_before = {n: f["value"] for n, f in form_before.items()}
            await self._announce(drv, f"Step {c.sop}: filling {', '.join(f['name'] for f in edits)}")
            for f in edits:
                await drv.set_field(f["name"], f["_desired"], f["_widget"])
                self._log(f"  {f['name']}: '{f['before']}' -> '{f['desired']}'")
            await self._shot(drv, c.id, "before_save")
            errors = await self._save_checked(drv, c, edits)
            if errors:
                raise ContaoError("Contao rejected the save: " + "; ".join(errors)[:300])
            await self._verify(drv, c, edits)
            side = self._collateral(snap_before, {n: f["value"] for n, f in (await self._form_state(drv)).items()}, {f["name"] for f in edits})
            await self._shot(drv, c.id, "after")
            for f in edits:
                f["status"] = "VERIFIED"
            msg = "Saved and verified by re-reading the record"
            if side:
                step["collateral"] = side
                msg += f". WARNING: {len(side)} other field(s) changed when Contao saved: {', '.join(side[:8])}"
                self._log(f"Step {c.sop}: {msg}", "warn")
            self._set(c.id, "APPLIED", msg)
            self._changelog({"step": c.id, "event": "after", "values": {f["name"]: f["_desired"] for f in edits}, "verified": True,
                             "collateral": side})
            self._log(f"Step {c.sop} verified.")
        except StaleRecordError as e:
            for f in edits:
                f["status"] = "NOT_WRITTEN"
            self._set(c.id, "FAILED", str(e))
            self._changelog({"step": c.id, "event": "stale", "reason": str(e)})
            self._log(f"Step {c.sop}: {e}", "error")
        except ContaoError as e:
            await self._rollback(drv, c, edits, before_state, str(e))

    @staticmethod
    async def _form_state(drv) -> Dict[str, Dict[str, str]]:
        """Type and value of every field of the open form; {} when the driver cannot read a whole form."""
        reader = getattr(drv, "read_form", None)
        if not reader:
            return {}
        try:
            return {n: {"type": f.get("type", ""), "value": normalize(f.get("value"))} for n, f in (await reader())["fields"].items()}
        except ContaoError:
            return {}

    def _save_backup(self, c: Change, step: Dict[str, Any], form: Dict[str, Dict[str, str]]):
        """Full-form copy of the record as it was just before the first write (restore point, SOP 15.4)."""
        folder = self.run_path / "backup"
        folder.mkdir(parents=True, exist_ok=True)
        data = {"step": c.id, "sop": c.sop, "title": c.title, "target": step["target"],
                "ref": {"do": c.target.do, "table": c.target.table, "id": c.target.id},
                "captured_at": datetime.now().isoformat(timespec="seconds"), "fields": form}
        (folder / f"{c.id}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def _collateral(before: Dict[str, str], after: Dict[str, str], edited: set) -> List[str]:
        """Fields we did not edit whose stored value differs after the save (Contao hooks / defaults)."""
        return sorted(n for n, v in after.items() if n in before and n not in edited and n not in IGNORE_SIDE_EFFECTS and before[n] != v)

    async def _save_checked(self, drv: BackendDriver, c: Change, edits: List[Dict[str, Any]]) -> List[str]:
        try:
            return await drv.save()
        except ContaoError:
            raise
        except Exception as e:
            # The save may have gone through; check before anything is retried (SOP 15.4: no duplicate saves).
            await drv.open_record(c.target)
            now = await drv.read_values([f["name"] for f in edits])
            if all(normalize(now[f["name"]].get("value")) == f["_desired"] for f in edits):
                self._log("Save raised an error but the values are stored - continuing with verification.", "warn")
                return []
            raise ContaoError(f"Save failed: {str(e)[:120]}")

    async def _verify(self, drv: BackendDriver, c: Change, edits: List[Dict[str, Any]]):
        await drv.open_record(c.target)
        now = await drv.read_values([f["name"] for f in edits])
        wrong = [f"{f['name']}: expected '{f['desired']}', stored '{_show(normalize(now[f['name']].get('value')))}'"
                 for f in edits if normalize(now[f["name"]].get("value")) != f["_desired"]]
        if wrong:
            raise ContaoError("Read-back mismatch - " + "; ".join(wrong))

    async def _rollback(self, drv: BackendDriver, c: Change, edits: List[Dict[str, Any]], before: Dict[str, str], reason: str):
        """Restores the previous values (never deletes the object, SOP 15.4)."""
        self._log(f"Step {c.sop} failed: {reason}. Checking stored values.", "error")
        restored, nothing_stored = False, False
        try:
            await drv.open_record(c.target)
            now = await drv.read_values(list(before))
            wrong = [f for f in edits if normalize(now[f["name"]].get("value")) != before[f["name"]]]
            if not wrong:
                restored = nothing_stored = True   # e.g. Contao rejected the save: nothing to undo
            else:
                for f in wrong:
                    await drv.set_field(f["name"], before[f["name"]], f["_widget"])
                if not await drv.save():
                    await drv.open_record(c.target)
                    now = await drv.read_values(list(before))
                    restored = all(normalize(now[n].get("value")) == v for n, v in before.items())
            await self._shot(drv, c.id, "after_rollback")
        except Exception as e:
            reason += f" | rollback error: {str(e)[:100]}"
        for f in edits:
            f["status"] = "ROLLED_BACK" if restored else "UNVERIFIED"
        if restored:
            note = "nothing was stored; previous values verified" if nothing_stored else "rolled back to the previous values and verified"
        else:
            note = "ROLLBACK COULD NOT BE VERIFIED - check this record manually"
        self._set(c.id, "FAILED", f"{reason}. {note}")
        self._changelog({"step": c.id, "event": "rollback", "restored": restored, "reason": reason})
        self._log(f"Step {c.sop}: {note}", "error" if not restored else "warn")

    # ------------------------------------------------------------------ report
    def _finish(self, started: float) -> Dict[str, Any]:
        for s in self.steps.values():
            for f in s["fields"]:
                for k in [k for k in f if k.startswith("_")]:
                    del f[k]
            if s["status"] in ("PENDING", "PLANNING", "APPLYING", "AWAITING_APPROVAL"):
                s["status"] = "NOT_RUN" if s["status"] == "PENDING" else "INTERRUPTED"
        counts: Dict[str, int] = {}
        for s in self.steps.values():
            counts[s["status"]] = counts.get(s["status"], 0) + 1
        m = self.manifest
        report = {
            "run_id": self.run_id, "kind": "configuration", "mode": self.mode, "verdict": self.verdict,
            "generated_at": datetime.now().isoformat(timespec="seconds"), "duration_s": round(time.time() - started, 1),
            "market": m.market, "environment": m.environment, "ticket": m.ticket, "approver": m.approver,
            "old_backend_url": m.old_backend_url, "new_backend_url": m.new_backend_url,
            "counts": counts, "steps": [self.steps[c.id] for c in self.order], "inventory": self.inventory,
        }
        self.run_path.mkdir(parents=True, exist_ok=True)
        (self.run_path / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        self._log(f"Report saved: {self.run_path / 'report.json'}")
        return report

"""In-memory background job manager: one comparison runs at a time; a new start cancels the previous one."""

import asyncio
import uuid
from typing import Any, Dict, Optional

from core.progress import ProgressReporter


class Job:
    def __init__(self, comparator, reporter: ProgressReporter):
        self.id = uuid.uuid4().hex[:12]
        self.comparator = comparator
        self.reporter = reporter
        self.status = "running"
        self.report: Optional[Dict[str, Any]] = None
        self.error: Optional[str] = None
        self.task: Optional[asyncio.Task] = None

    async def _run(self):
        try:
            self.report = await self.comparator.run_full_comparison()
            self.status = "done"
            self.reporter.phase("Completed", 100)
        except asyncio.CancelledError:
            self.status = "cancelled"
            self.reporter.log("Run cancelled.", "warn")
        except Exception as e:  # surfaced to the dashboard
            self.status = "failed"
            self.error = f"{type(e).__name__}: {e}"
            self.reporter.log(f"Run failed: {self.error}", "error")

    def cancel(self):
        self.reporter.cancelled = True
        if self.task and not self.task.done():
            self.task.cancel()

    def public(self, after: int = -1) -> Dict[str, Any]:
        return {
            "job_id": self.id, "status": self.status, "phase": self.reporter.phase_name,
            "percent": 100 if self.status == "done" else self.reporter.percent,
            "events": self.reporter.since(after), "error": self.error,
            "run_id": (self.report or {}).get("run_id") or getattr(self.comparator, "run_id", None),
        }


class JobManager:
    def __init__(self):
        self.jobs: Dict[str, Job] = {}

    def active(self) -> Optional[Job]:
        return next((j for j in self.jobs.values() if j.status == "running"), None)

    def start(self, comparator, reporter: ProgressReporter) -> Job:
        previous = self.active()
        if previous:
            previous.cancel()
        job = Job(comparator, reporter)
        self.jobs[job.id] = job
        job.task = asyncio.create_task(job._run())
        for old_id in list(self.jobs)[:-10]:  # keep the last 10 jobs in memory
            if self.jobs[old_id].status != "running":
                del self.jobs[old_id]
        return job

    def get(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

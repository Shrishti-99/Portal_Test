"""Progress reporting shared by the dashboard (job API), the CLI and the comparator."""

import asyncio
import time
from typing import Any, Callable, Dict, List, Optional


class ProgressReporter:
    """Collects timestamped events and the current phase/percentage. Thread-safe enough for one asyncio loop."""

    def __init__(self, echo: bool = False, on_event: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.events: List[Dict[str, Any]] = []
        self.phase_name = "Queued"
        self.percent = 0
        self.echo = echo
        self.on_event = on_event
        self.cancelled = False
        self._t0 = time.time()

    def log(self, message: str, level: str = "info"):
        event = {"n": len(self.events), "t": round(time.time() - self._t0, 1), "level": level,
                 "phase": self.phase_name, "message": message}
        self.events.append(event)
        if len(self.events) > 2000:
            del self.events[:500]
        if self.echo:
            print(f"[{self.phase_name}] {message}", flush=True)
        if self.on_event:
            self.on_event(event)

    def phase(self, name: str, percent: Optional[int] = None):
        self.phase_name = name
        if percent is not None:
            self.percent = max(self.percent, min(100, int(percent)))
        self.log(f"== {name} ==", "phase")

    def advance(self, percent: int):
        self.percent = max(self.percent, min(100, int(percent)))

    def since(self, after: int = -1) -> List[Dict[str, Any]]:
        return [e for e in self.events if e["n"] > after]

    def check_cancelled(self):
        if self.cancelled:
            raise asyncio.CancelledError()

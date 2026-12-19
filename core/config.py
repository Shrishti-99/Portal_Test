"""
Run settings and user-editable false-positive ignore rules.
Ignore rules live in config/ignore_rules.json and are merged on top of the built-in defaults.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
IGNORE_RULES_PATH = BASE_DIR / "config" / "ignore_rules.json"

TEST_MODES = ("FULL", "QUICK", "INCREMENTAL", "TARGETED")

DEFAULT_IGNORE_RULES: Dict[str, List[str]] = {
    # Third-party / tracking hosts whose failures say nothing about the portal itself.
    "ignored_hosts": [
        "google-analytics.com", "googletagmanager.com", "doubleclick.net", "hotjar.com", "clarity.ms",
        "facebook.net", "facebook.com", "linkedin.com", "licdn.com", "twitter.com", "youtube.com",
        "cookiebot.com", "onetrust.com", "cookielaw.org", "gstatic.com", "googleapis.com"
    ],
    # net::ERR_ABORTED is what Chromium reports when a navigation cancels an in-flight request.
    "ignored_failure_reasons": ["net::ERR_ABORTED", "NS_BINDING_ABORTED", "net::ERR_BLOCKED_BY_CLIENT"],
    # Regexes matched against console messages and URLs.
    "ignored_message_patterns": [
        r"favicon", r"ResizeObserver loop", r"Failed to load resource: net::ERR_BLOCKED_BY_CLIENT",
        r"Download the React DevTools", r"\[Violation\]", r"third-party cookie", r"Autofocus processing was blocked"
    ],
}


@dataclass
class IgnoreRules:
    ignored_hosts: List[str] = field(default_factory=list)
    ignored_failure_reasons: List[str] = field(default_factory=list)
    ignored_message_patterns: List[str] = field(default_factory=list)

    def __post_init__(self):
        self._patterns = [re.compile(p, re.IGNORECASE) for p in self.ignored_message_patterns]

    def host_ignored(self, host: Optional[str]) -> bool:
        host = (host or "").lower()
        return any(host == h or host.endswith("." + h) for h in self.ignored_hosts)

    def failure_ignored(self, reason: Optional[str]) -> bool:
        reason = reason or ""
        return any(r.lower() in reason.lower() for r in self.ignored_failure_reasons)

    def message_ignored(self, text: Optional[str]) -> bool:
        text = text or ""
        return any(p.search(text) for p in self._patterns)


def load_ignore_rules(path: Optional[Path] = None) -> IgnoreRules:
    merged = {k: list(v) for k, v in DEFAULT_IGNORE_RULES.items()}
    rules_path = path or IGNORE_RULES_PATH
    try:
        user = json.loads(rules_path.read_text(encoding="utf-8"))
        for key in merged:
            for value in user.get(key, []):
                if value not in merged[key]:
                    merged[key].append(value)
    except (OSError, ValueError):
        pass
    return IgnoreRules(**merged)


@dataclass
class RunSettings:
    test_mode: str = "FULL"
    headless: bool = False            # foreground (visible) browser by default
    slow_mo_ms: int = 0               # >0 slows every browser action so a human can follow along
    ignore_tls_errors: bool = False
    max_depth: int = 3
    max_pages: int = 40
    max_deep_pages: int = 30
    target_paths: List[str] = field(default_factory=list)
    languages: List[str] = field(default_factory=list)
    reuse_session: bool = False
    confirm_findings: bool = True     # re-run every finding once and drop what does not reproduce

    def __post_init__(self):
        self.test_mode = (self.test_mode or "FULL").upper()
        if self.test_mode not in TEST_MODES:
            raise ValueError(f"test_mode must be one of {', '.join(TEST_MODES)}")
        self.max_depth = max(1, min(int(self.max_depth), 6))
        self.max_pages = max(5, min(int(self.max_pages), 300))
        self.max_deep_pages = max(1, min(int(self.max_deep_pages), 150))
        self.slow_mo_ms = max(0, min(int(self.slow_mo_ms), 2000))
        self.languages = [l.strip().lower() for l in self.languages if l and l.strip()]
        self.target_paths = [p.strip() for p in self.target_paths if p and p.strip()]

    def public(self) -> Dict[str, object]:
        """Settings safe to store in reports (no credentials live here)."""
        return dict(self.__dict__)

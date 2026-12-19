"""
Console / network error monitor.

Errors are collected on BOTH portals. A New-portal error is only a regression if the same normalized signature was
not also seen on the Old portal (baseline). Third-party noise and cancelled requests are filtered by IgnoreRules.
"""

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from playwright.async_api import Page

from core.config import IgnoreRules

BLOCKING_RESOURCE_TYPES = {"document", "script", "stylesheet", "xhr", "fetch"}


def normalize_resource(url: str, market: Optional[str] = None) -> str:
    """Host-independent resource key: path without market prefix, query, long ids or numbers."""
    parsed = urlparse(url or "")
    path = parsed.path or "/"
    if market and (path.startswith(f"/{market}/") or path == f"/{market}"):
        path = path[len(market) + 1:] or "/"
    path = re.sub(r"[0-9a-f]{8,}", "#", path, flags=re.IGNORECASE)
    path = re.sub(r"\d+", "#", path)
    return path.rstrip("/").lower() or "/"


def normalize_message(text: str, market: Optional[str] = None) -> str:
    text = re.sub(r"https?://[^\s'\"]+", lambda m: normalize_resource(m.group(0), market), text or "")
    text = re.sub(r"\d+", "#", text)
    return re.sub(r"\s+", " ", text).strip().lower()[:240]


def signature(record: Dict[str, Any]) -> str:
    return f"{record['kind']}|{record.get('status_code') or ''}|{record['resource_key']}|{record.get('message_key', '')}"


class ErrorCollector:
    def __init__(self, portal: str, base_url: str, market: Optional[str], rules: IgnoreRules):
        self.portal = portal
        self.host = (urlparse(base_url).hostname or "").lower()
        self.market = market
        self.rules = rules
        self.records: Dict[str, Dict[str, Any]] = {}
        self.ignored = 0
        self._page: Optional[Page] = None

    def attach(self, page: Page):
        self._page = page
        page.on("console", self._on_console)
        page.on("requestfailed", self._on_request_failed)
        page.on("response", self._on_response)

    def _page_url(self) -> str:
        try:
            return self._page.url if self._page else ""
        except Exception:
            return ""

    def _record(self, kind: str, type_label: str, resource: str, status_code: Optional[int], message: str,
                resource_type: str, severity: str, explanation: str, recommendation: str):
        page_url = self._page_url()
        rec = {
            "portal": self.portal, "kind": kind, "type": type_label, "status_code": status_code,
            "resource_type": resource_type, "severity": severity,
            "resource_key": normalize_resource(resource, self.market), "message_key": normalize_message(message, self.market),
            "browser_page_url": page_url, "failed_resource": resource, "human_explanation": explanation,
            "reproduce_guide": f"Open {page_url or resource} in a browser with DevTools (F12) open and watch the Console/Network tabs.",
            "recommendation": recommendation, "count": 1,
            "blocking": bool(status_code and (status_code >= 500 or (status_code == 404 and resource_type in BLOCKING_RESOURCE_TYPES))),
        }
        sig = signature(rec)
        if sig in self.records:
            self.records[sig]["count"] += 1
        else:
            rec["signature"] = sig
            self.records[sig] = rec

    def _on_console(self, msg):
        if msg.type != "error":
            return
        loc = (msg.location or {}) if hasattr(msg, "location") else {}
        url = loc.get("url") or self._page_url()
        if self.rules.host_ignored(urlparse(url).hostname) or self.rules.message_ignored(msg.text) or self.rules.message_ignored(url):
            self.ignored += 1
            return
        self._record("console", "Console ERROR", url, None, msg.text, "console", "MEDIUM",
                     f"JavaScript/console error on {self._page_url()}: {msg.text[:300]}",
                     "Inspect the failing script and fix the runtime error.")

    def _on_request_failed(self, request):
        reason = request.failure or ""
        host = urlparse(request.url).hostname
        if self.rules.failure_ignored(reason) or self.rules.host_ignored(host) or self.rules.message_ignored(request.url):
            self.ignored += 1
            return
        self._record("request", f"Failed Request ({request.method})", request.url, None, reason, request.resource_type, "MEDIUM",
                     f"Network call from {self._page_url()} to {request.url} failed ({reason}).",
                     "Verify endpoint availability, CORS and TLS configuration.")

    def _on_response(self, response):
        status = response.status
        if status < 400:
            return
        host = (urlparse(response.url).hostname or "").lower()
        if host != self.host or self.rules.host_ignored(host) or self.rules.message_ignored(response.url):
            return  # only the portal's own responses; third parties are not portal defects
        rtype = response.request.resource_type
        sev = "HIGH" if (status >= 500 or rtype in BLOCKING_RESOURCE_TYPES) else "LOW"
        self._record("http", f"HTTP {status} Error", response.url, status, "", rtype, sev,
                     f"{rtype} {response.url} returned HTTP {status} while loading {self._page_url()}.",
                     "Fix the missing/failing resource or its routing.")

    def snapshot(self) -> List[Dict[str, Any]]:
        return list(self.records.values())


def split_regressions(old_records: List[Dict[str, Any]], new_records: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Returns (regressions, pre_existing). Pre-existing = same signature already present on the Old portal."""
    old_sigs = {r["signature"] for r in old_records}
    old_resource_http = {(r["status_code"], r["resource_key"]) for r in old_records if r["kind"] == "http"}
    regressions, pre_existing = [], []
    for rec in new_records:
        same = rec["signature"] in old_sigs or (rec["kind"] == "http" and (rec["status_code"], rec["resource_key"]) in old_resource_http)
        (pre_existing if same else regressions).append(rec)
    return regressions, pre_existing

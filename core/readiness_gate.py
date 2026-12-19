"""
Production Readiness Gate Evaluator
Evaluates explicit release criteria:
- READY FOR PRODUCTION
- NOT READY FOR PRODUCTION
- VALIDATION INCOMPLETE
Never manufactures a high pass percentage or automatically approves blocking defects.
Partial-scope runs (QUICK / TARGETED / INCREMENTAL) and checks that could not be executed can never yield READY.
"""

from typing import Any, Dict, List, Optional

READY = "READY FOR PRODUCTION"
NOT_READY = "NOT READY FOR PRODUCTION"
INCOMPLETE = "VALIDATION INCOMPLETE"


class ReadinessGate:
    def evaluate_readiness(
        self,
        summary: Dict[str, Any],
        missing_items: List[Dict[str, Any]],
        errors: List[Dict[str, Any]],
        coverage_metrics: Dict[str, Any],
        deep_findings: Optional[List[Dict[str, Any]]] = None,
        scope_note: Optional[str] = None,
        not_tested_notes: Optional[List[str]] = None,
        limitations: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Evaluates overall production readiness against non-negotiable release criteria."""
        gate_status = READY
        blocking_reasons: List[str] = []
        deep_findings = deep_findings or []

        def incomplete(reason: str):
            nonlocal gate_status
            if gate_status == READY:
                gate_status = INCOMPLETE
            blocking_reasons.append(reason)

        def not_ready(reason: str):
            nonlocal gate_status
            gate_status = NOT_READY
            blocking_reasons.append(reason)

        # Gate 1: Authentication Integrity
        if not summary.get("old_auth_success") or not summary.get("new_auth_success"):
            not_ready("Authentication failed on one or both portals.")

        # Gate 2: detailed parity defects (only reproducible ones are ever reported)
        high = [f for f in deep_findings if f.get("severity") == "HIGH"
                and f.get("status") in ("MISSING", "COLUMN_MISSING", "DIFFERENT", "LANGUAGE_MISMATCH")]
        if high:
            distinct = len({f.get("issue_key") or id(f) for f in high})
            raw = f" ({len(high)} raw findings across pages)" if distinct != len(high) else ""
            not_ready(f"{distinct} distinct parity defect(s) (missing buttons/columns/fields or wrong behavior) vs the Old Portal{raw}.")

        not_tested = [f for f in deep_findings if f.get("status") in ("BLOCKED", "NOT_TESTED")]
        if not_tested:
            incomplete(f"{len(not_tested)} detailed check(s) could not be executed (NOT TESTED).")
        for note in not_tested_notes or []:
            incomplete(note)

        # Gate 3: Zero Critical Missing Items / Regressions
        if missing_items:
            not_ready(f"{len(missing_items)} baseline feature(s) from the Old Portal are MISSING in the New Portal.")

        # Gate 4: Zero blocking runtime errors that are NEW in the candidate (baseline-diffed)
        blocking_errors = [e for e in errors if e.get("blocking")]
        if blocking_errors:
            not_ready(f"{len(blocking_errors)} blocking HTTP error(s) or broken endpoint(s) detected in the New Portal that the Old Portal does not have.")

        # Gate 5: Discovery and Execution Coverage
        page_cov = coverage_metrics.get("page_coverage_pct")
        if page_cov is not None and page_cov < 60:
            incomplete(f"Page mapping coverage ({page_cov}%) is below the minimum audit threshold.")

        # Gate 6: scope
        if scope_note:
            incomplete(scope_note)

        return {
            "verdict": gate_status,
            "is_ready": gate_status == READY,
            "blocking_reasons": blocking_reasons,
            "total_blockers": len(blocking_reasons),
            "limitations": limitations or [],
            "recommendation": (
                "Proceed with production migration."
                if gate_status == READY
                else "Do not deploy to production until all blocking defects are resolved and all checks have been executed."
            ),
        }

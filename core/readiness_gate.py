"""
Production Readiness Gate Evaluator
Evaluates explicit release criteria:
- READY FOR PRODUCTION
- NOT READY FOR PRODUCTION
- VALIDATION INCOMPLETE
- READY WITH APPROVED EXCEPTIONS
Never manufactures a high pass percentage or automatically approves blocking defects.
"""

from typing import Dict, List, Any


class ReadinessGate:
    def __init__(self):
        pass

    def evaluate_readiness(
        self,
        summary: Dict[str, Any],
        missing_items: List[Dict[str, Any]],
        errors: List[Dict[str, Any]],
        coverage_metrics: Dict[str, Any],
        deep_findings: List[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Evaluates overall production readiness against non-negotiable release criteria."""
        gate_status = "READY FOR PRODUCTION"
        blocking_reasons = []
        deep_findings = deep_findings or []

        high = [f for f in deep_findings if f.get("severity") == "HIGH" and f.get("status") in ("MISSING", "COLUMN_MISSING", "DIFFERENT", "LANGUAGE_MISMATCH")]
        if high:
            gate_status = "NOT READY FOR PRODUCTION"
            blocking_reasons.append(f"{len(high)} detailed parity defect(s) (missing buttons/columns/fields or wrong behavior) vs the Old Portal.")
        not_tested = [f for f in deep_findings if f.get("status") in ("BLOCKED", "NOT_TESTED")]
        if not_tested:
            if gate_status == "READY FOR PRODUCTION":
                gate_status = "VALIDATION INCOMPLETE"
            blocking_reasons.append(f"{len(not_tested)} detailed check(s) could not be executed (NOT TESTED).")

        # Gate 1: Authentication Integrity
        if not summary.get("old_auth_success") or not summary.get("new_auth_success"):
            gate_status = "NOT READY FOR PRODUCTION"
            blocking_reasons.append("Authentication failed on one or both portals.")

        # Gate 2: Zero Critical Missing Items / Regressions
        if len(missing_items) > 0:
            gate_status = "NOT READY FOR PRODUCTION"
            blocking_reasons.append(
                f"{len(missing_items)} baseline feature(s) from the Old Portal are MISSING in the New Portal."
            )

        # Gate 3: Zero Critical / High Runtime Errors in New Portal
        critical_errors = [e for e in errors if "404" in str(e) or "500" in str(e) or "Fatal" in str(e)]
        if len(critical_errors) > 0:
            gate_status = "NOT READY FOR PRODUCTION"
            blocking_reasons.append(
                f"{len(critical_errors)} critical HTTP error(s) or broken endpoint(s) detected in the New Portal."
            )

        # Gate 4: Discovery and Execution Coverage
        page_cov = coverage_metrics.get("page_coverage_pct", 0)
        if page_cov < 60:
            if gate_status == "READY FOR PRODUCTION":
                gate_status = "VALIDATION INCOMPLETE"
            blocking_reasons.append(f"Portal discovery coverage ({page_cov}%) is below minimum audit threshold.")

        return {
            "verdict": gate_status,
            "is_ready": (gate_status == "READY FOR PRODUCTION"),
            "blocking_reasons": blocking_reasons,
            "total_blockers": len(blocking_reasons),
            "recommendation": (
                "Proceed with production migration."
                if gate_status == "READY FOR PRODUCTION"
                else "Do not deploy to production until all blocking defects are resolved."
            )
        }

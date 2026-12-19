from core.readiness_gate import INCOMPLETE, NOT_READY, READY, ReadinessGate

OK = {"old_auth_success": True, "new_auth_success": True}


def gate(**kw):
    args = dict(summary=OK, missing_items=[], errors=[], coverage_metrics={"page_coverage_pct": 100}, deep_findings=[])
    args.update(kw)
    return ReadinessGate().evaluate_readiness(**args)


def test_clean_full_run_is_ready():
    assert gate()["verdict"] == READY


def test_auth_failure_blocks():
    assert gate(summary={"old_auth_success": True, "new_auth_success": False})["verdict"] == NOT_READY


def test_missing_app_blocks():
    assert gate(missing_items=[{"title": "x"}])["verdict"] == NOT_READY


def test_only_blocking_errors_block_and_url_text_is_irrelevant():
    harmless = {"type": "Console ERROR", "human_explanation": "see https://x/404-page and 500 items", "blocking": False}
    assert gate(errors=[harmless])["verdict"] == READY
    assert gate(errors=[{"blocking": True}])["verdict"] == NOT_READY


def test_not_tested_and_partial_scope_are_never_ready():
    assert gate(deep_findings=[{"status": "BLOCKED"}])["verdict"] == INCOMPLETE
    assert gate(scope_note="Partial-scope run")["verdict"] == INCOMPLETE
    assert gate(not_tested_notes=["catalog unreadable"])["verdict"] == INCOMPLETE
    assert gate(coverage_metrics={"page_coverage_pct": 30})["verdict"] == INCOMPLETE


def test_high_parity_defect_blocks_but_low_order_issue_does_not():
    assert gate(deep_findings=[{"severity": "HIGH", "status": "MISSING"}])["verdict"] == NOT_READY
    assert gate(deep_findings=[{"severity": "MEDIUM", "status": "ORDER_MISMATCH"}])["verdict"] == READY


def test_gate_counts_distinct_issues_not_raw_findings():
    same = [{"severity": "HIGH", "status": "MISSING", "issue_key": "k"} for _ in range(6)]
    reasons = gate(deep_findings=same)["blocking_reasons"]
    assert reasons[0].startswith("1 distinct parity defect") and "6 raw findings" in reasons[0]

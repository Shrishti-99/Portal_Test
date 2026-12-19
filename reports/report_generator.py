"""
Comprehensive Report Generator
Assembles multi-dimensional reports:
1. Executive Summary
2. Page-by-Page Comparison Matrix
3. Detailed Defect Register (every defect carries a stable fingerprint for run-to-run comparison)
4. Document and Link Discrepancy Registry
5. UI and Layout Differences
6. Coverage and Audit Limitations
7. Migration Difference Explorer Data
"""

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse


def _path_key(url: str) -> str:
    path = urlparse(url or "").path.rstrip("/").lower()
    return re.sub(r"^/[a-z]{2,4}(?=/)", "", path) or "/"  # drop a leading market code such as /mme


_WS = re.compile(r"\s+")


def make_fingerprint(category: str, title: str, url: str = "") -> str:
    return f"{category.lower()}|{_WS.sub(' ', title).strip().lower()}|{_path_key(url)}"


class ReportGenerator:
    def build_full_report(
        self,
        summary: Dict[str, Any],
        mapped_pages: List[Dict[str, Any]],
        detailed_items: List[Dict[str, Any]],
        missing_items: List[Dict[str, Any]],
        errors: List[Dict[str, Any]],
        ui_discrepancies: List[Dict[str, Any]],
        new_additions: List[Dict[str, Any]],
        mismatches: List[Dict[str, Any]],
        document_diffs: List[Dict[str, Any]],
        functional_results: List[Dict[str, Any]],
        readiness: Dict[str, Any],
        deep_findings: Optional[List[Dict[str, Any]]] = None,
        preexisting_errors: Optional[List[Dict[str, Any]]] = None,
        suppressed: Optional[List[Dict[str, Any]]] = None,
        settings: Optional[Dict[str, Any]] = None,
        triage: Optional[Dict[str, Any]] = None,
        page_evidence: Optional[List[Dict[str, Any]]] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Combines all validation findings into a structured, auditable enterprise report."""
        deep_findings = deep_findings or []
        defect_register: List[Dict[str, Any]] = []
        counter = 1

        for f in deep_findings:
            if f["status"] == "ADDED" or f.get("accepted"):
                continue
            defect_register.append({
                "defect_id": f["id"],
                "title": f"{f['area']}: {f['check']}",
                "category": f["area"],
                "severity": "CRITICAL" if f["severity"] == "HIGH" else f["severity"],
                "old_url": f["page_old"],
                "new_url": f["page_new"],
                "expected": f["old_value"],
                "actual": f["new_value"],
                "steps_to_reproduce": f"Open {f['page_old']} and {f['page_new']} and compare: {f['explanation']}",
                "recommended_fix": f["recommendation"],
                "confidence": f.get("confidence", "UNCONFIRMED"),
                "evidence": f.get("evidence"),
                "fingerprint": make_fingerprint(f["area"], f["check"], f["page_old"]),
            })

        for item in missing_items:
            defect_register.append({
                "defect_id": f"DEF-{counter:03d}",
                "title": f"Missing Feature: {item['title']}",
                "category": item.get("category", "General"),
                "severity": "CRITICAL",
                "old_url": item.get("old_direct_url", ""),
                "new_url": item.get("new_direct_url", "NOT PRESENT"),
                "expected": f"Feature '{item['title']}' should be present and launchable on New Portal.",
                "actual": "Feature is completely absent from the New Portal.",
                "steps_to_reproduce": f"1. Navigate to {item.get('old_source_page')}\n2. Observe '{item['title']}' exists.\n3. Navigate to {item.get('new_source_page')}\n4. Item is not listed.",
                "recommended_fix": item.get("recommendation", "Restore missing feature in New Portal catalog."),
                "confidence": "CONFIRMED",
                "fingerprint": make_fingerprint("missing feature", item["title"]),
            })
            counter += 1

        for err in errors:
            defect_register.append({
                "defect_id": f"DEF-{counter:03d}",
                "title": f"Technical Failure: {err.get('type', 'Error')} {err.get('resource_key', '')}".strip(),
                "category": "Technical Error",
                "severity": "CRITICAL" if err.get("blocking") else err.get("severity", "HIGH"),
                "old_url": summary.get("old_portal_url", ""),
                "new_url": err.get("browser_page_url", ""),
                "expected": "Page should load without errors that the Old Portal does not also have.",
                "actual": err.get("human_explanation", "Error encountered"),
                "steps_to_reproduce": err.get("reproduce_guide", "Open URL in browser."),
                "recommended_fix": err.get("recommendation", "Resolve server/routing configuration."),
                "confidence": "CONFIRMED",
                "fingerprint": make_fingerprint("technical error", err.get("signature", err.get("type", "")), ""),
            })
            counter += 1

        for mm in mismatches:
            defect_register.append({
                "defect_id": f"DEF-{counter:03d}",
                "title": f"Target URL Mismatch: {mm['title']}",
                "category": "Routing / Configuration",
                "severity": "MEDIUM",
                "old_url": mm.get("old_direct_url", ""),
                "new_url": mm.get("new_direct_url", ""),
                "expected": "Both portals should route to the identical destination.",
                "actual": f"Old points to '{mm.get('old_direct_url')}', New points to '{mm.get('new_direct_url')}'.",
                "steps_to_reproduce": f"Compare click destination of '{mm['title']}' on Old Portal vs New Portal.",
                "recommended_fix": mm.get("recommendation", "Align target URLs."),
                "confidence": "CONFIRMED",
                "fingerprint": make_fingerprint("target mismatch", mm["title"]),
            })
            counter += 1

        for d in document_diffs:
            if d.get("status") != "FAIL":
                continue
            defect_register.append({
                "defect_id": f"DEF-{counter:03d}",
                "title": f"Document {d.get('classification', 'ISSUE').title()}: {d['document_name']}",
                "category": "Documents",
                "severity": "CRITICAL" if d.get("classification") == "MISSING" else "HIGH",
                "old_url": d.get("old_url", ""),
                "new_url": d.get("new_url") or "NOT PRESENT",
                "expected": "Document is accessible on the New Portal.",
                "actual": d.get("details", ""),
                "steps_to_reproduce": f"Open {d.get('old_url')} and compare with the New Portal document list.",
                "recommended_fix": "Restore or re-link the document.",
                "confidence": "CONFIRMED",
                "fingerprint": make_fingerprint("document", d["document_name"]),
            })
            counter += 1

        summary = dict(summary)
        summary["suppressed_unstable_count"] = len(suppressed or [])
        summary["preexisting_error_count"] = len(preexisting_errors or [])

        report = {
            "executive_summary": {
                "old_portal": summary.get("old_portal_url"),
                "new_portal": summary.get("new_portal_url"),
                "production_readiness": readiness.get("verdict"),
                "total_items_checked": len(detailed_items),
                "passed_count": summary.get("identical_count", 0),
                "missing_count": len(missing_items),
                "mismatch_count": len(mismatches),
                "error_count": len(errors),
                "ui_discrepancy_count": len(ui_discrepancies),
                "addition_count": len(new_additions),
                "readiness_blockers": readiness.get("blocking_reasons", []),
                "limitations": readiness.get("limitations", []),
                "recommendation": readiness.get("recommendation"),
            },
            "defect_register": defect_register,
            "page_comparison_matrix": mapped_pages,
            "detailed_items": detailed_items,
            "missing_in_new": missing_items,
            "errors_in_new": errors,
            "errors_preexisting": preexisting_errors or [],
            "suppressed_unstable_findings": suppressed or [],
            "ui_discrepancies": ui_discrepancies,
            "new_additions": new_additions,
            "mismatched_targets": mismatches,
            "document_diffs": document_diffs,
            "functional_results": functional_results,
            "deep_parity_findings": deep_findings,
            "settings": settings or {},
            "triage": triage or {"issues": [], "bundles": [], "summary": {}},
            "page_evidence": page_evidence or [],
            "summary": summary,
        }
        report.update(meta or {})
        return report

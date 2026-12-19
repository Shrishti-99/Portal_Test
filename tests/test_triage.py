from core.accepted import accept, load_accepted, revoke
from reports.triage import build_triage, issue_key


def finding(page, check, area="Buttons & Controls", status="MISSING", severity="HIGH", items=None, evidence=None, fid="PAR-001"):
    return {"id": fid, "page_old": page + "/old", "page_new": page, "area": area, "check": check, "status": status,
            "severity": severity, "old_value": "Present", "new_value": "NOT FOUND", "explanation": "x", "recommendation": "y",
            "items": items or [], "evidence": evidence}


def test_same_root_cause_on_every_page_and_region_is_one_issue():
    fs = [finding(f"https://n/p{i}", f"Control present in Old: link-button 'Logout' ({r})", fid=f"PAR-{i}{r}")
          for i in range(6) for r in ("header", "navigation")]
    t = build_triage(fs, pages_tested=6)
    assert len(t["issues"]) == 1
    issue = t["issues"][0]
    assert issue["finding_count"] == 12 and issue["page_count"] == 6 and issue["site_wide"] is True
    assert t["summary"]["raw_findings"] == 12


def test_different_controls_are_separate_issues_but_share_a_bundle():
    fs = [finding("https://n/a", "Control present in Old: link-button 'A' (header)"),
          finding("https://n/a", "Control present in Old: link-button 'B' (header)")]
    t = build_triage(fs, pages_tested=1)
    assert len(t["issues"]) == 2 and len(t["bundles"]) == 1 and t["bundles"][0]["issue_count"] == 2


def test_count_in_list_checks_does_not_split_issues_but_different_items_do():
    a = finding("https://n/a", "Footer Links: 6 item(s) missing", "Footer Links", items=["A", "B"])
    b = finding("https://n/b", "Footer Links: 6 item(s) missing", "Footer Links", items=["A", "B"])
    c = finding("https://n/c", "Footer Links: 6 item(s) missing", "Footer Links", items=["Z"])
    assert issue_key(a) == issue_key(b) != issue_key(c)


def test_hover_is_classified_as_design_and_added_findings_are_ignored():
    fs = [finding("https://n/a", "Different hover colour on 'HOME' (header)", "Hover State", "HOVER_DIFFERENT", "LOW"),
          finding("https://n/a", "New controls added", status="ADDED", severity="INFO")]
    t = build_triage(fs, 1)
    assert [i["class"] for i in t["issues"]] == ["DESIGN"] and t["summary"]["raw_findings"] == 1


def test_accepted_issue_is_flagged_and_sorted_last(tmp_path):
    fs = [finding("https://n/a", "Control present in Old: link-button 'A' (header)"),
          finding("https://n/a", "Control present in Old: link-button 'B' (header)")]
    key_a = issue_key(fs[0])
    path = tmp_path / "acc.json"
    accept(key_a, "A", "redesign", path)
    t = build_triage(fs, 1, load_accepted(path))
    assert [i["accepted"] for i in t["issues"]] == [False, True] and t["summary"]["active_issues"] == 1
    revoke(key_a, path)
    assert load_accepted(path) == {}


def test_renamed_issue_title_keeps_its_scope():
    f = finding("https://n/a", "Dropdown Menus 'INFO': 3 label(s) reworded (same link target)", "Dropdown Menus", "RENAMED", "LOW", items=["'A' -> 'B'"])
    assert build_triage([f], 1)["issues"][0]["title"].startswith("Dropdown Menus 'INFO'")

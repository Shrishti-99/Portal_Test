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
    assert [i["class"] for i in t["issues"]] == ["COSMETIC"] and t["summary"]["raw_findings"] == 1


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



# ---------------------------------------------------------------- precise "expected"
from reports.triage import base_key, covered_keys, is_accepted, item_key, kind_key, page_key


def order_finding(page, moved):
    return finding(page, "Navigation Menu: order differs from Old (1 item(s) out of place)", "Navigation Menu", "ORDER_MISMATCH", "MEDIUM",
                   items=[f"position {i}: old '{a}' / new '{b}'" for i, (a, b) in enumerate(moved, 1)])


def test_different_reorderings_are_different_issues_so_accepting_one_keeps_the_other():
    a, b = order_finding("https://n/a", [("Terms", "Privacy")]), order_finding("https://n/b", [("Home", "Apps")])
    assert issue_key(a) != issue_key(b)
    same_elsewhere = order_finding("https://n/c", [("Terms", "Privacy")])   # same reordering on another page, other position
    same_elsewhere["items"] = ["position 7: old 'Terms' / new 'Privacy'"]
    assert issue_key(a) == issue_key(same_elsewhere)
    accepted = {issue_key(a): {}}
    assert is_accepted(a, accepted) and is_accepted(same_elsewhere, accepted) and not is_accepted(b, accepted)


def test_accept_on_this_page_only_leaves_other_pages_active():
    fs = [finding(f"https://n/p{i}", "Control present in Old: link-button 'Logout' (header)", fid=f"F{i}") for i in range(3)]
    key = issue_key(fs[0])
    t = build_triage(fs, 3, {page_key(key, "https://n/p1"): {}})
    issue = t["issues"][0]
    assert not issue["accepted"] and issue["partially_accepted"]
    assert [p["accepted"] for p in issue["pages"]] == [False, True, False]
    assert [is_accepted(f, {page_key(key, "https://n/p1"): {}}) for f in fs] == [False, True, False]
    everything = {page_key(key, f"https://n/p{i}"): {} for i in range(3)}
    assert build_triage(fs, 3, everything)["issues"][0]["accepted"]


def test_accept_single_item_of_a_list_issue():
    f = finding("https://n/a", "Footer Links: 3 item(s) missing", "Footer Links", items=["Terms of Use", "Privacy", "Imprint"])
    base = base_key(f)
    one = {item_key(base, "MISSING", "Imprint"): {}}
    issue = build_triage([f], 1, one)["issues"][0]
    assert not issue["accepted"] and issue["partially_accepted"]
    assert [i["accepted"] for i in issue["item_states"]] == [False, False, True]
    all_three = {item_key(base, "MISSING", i): {} for i in f["items"]}
    assert build_triage([f], 1, all_three)["issues"][0]["accepted"] and is_accepted(f, all_three)


def test_layout_and_renamed_findings_are_cosmetic_not_regressions():
    lay = finding("https://n/a", "Pagination: right-aligned on Old, left-aligned on New", "Layout / Position", "LAYOUT", "LOW")
    ren = finding("https://n/a", "Navigation Menu: 3 label(s) reworded (same link target)", "Navigation Menu", "RENAMED", "LOW", items=["'A' -> 'B'"])
    t = build_triage([lay, ren], 1)
    assert {i["class"] for i in t["issues"]} == {"COSMETIC"} and t["summary"]["design_changes"] == 2


def test_expected_applies_to_every_market_and_portal():
    hu = finding("https://hu.portal.mazdaeur.com/news", "Control present in Old: link-button 'A' (header)")
    de = finding("https://de.portal.mazdaeur.com/news", "Control present in Old: link-button 'A' (header)")
    assert issue_key(hu) == issue_key(de) and page_key(issue_key(hu), hu["page_new"]) == page_key(issue_key(de), de["page_new"])
    everywhere = {issue_key(hu): {}}
    page_only = {page_key(issue_key(hu), hu["page_new"]): {}}
    assert is_accepted(de, everywhere) and is_accepted(de, page_only)


def hover(page, label):
    return finding(page, f"Different hover colour on '{label}' (header)", "Hover State", "HOVER_DIFFERENT", "LOW")


def test_a_whole_kind_can_be_marked_expected_for_every_future_scan_and_market():
    rule = {kind_key("Hover State", "HOVER_DIFFERENT"): {}}
    fs = [hover("https://dk.portal.mazdaeur.com/a", "AFDELING"), hover("https://hu.portal.mazdaeur.com/b", "OSZTALY")]   # other country, other wording
    other = finding("https://dk.portal.mazdaeur.com/a", "Control present in Old: link-button 'Logout' (header)")
    t = build_triage(fs + [other], 2, rule)
    assert [i["accepted"] for i in t["issues"] if i["area"] == "Hover State"] == [True, True]
    assert [i["accepted"] for i in t["issues"] if i["area"] == "Buttons & Controls"] == [False]
    assert t["issues"][0]["kind_key"] and all(is_accepted(f, rule) for f in fs) and not is_accepted(other, rule)


def test_marking_a_list_issue_covers_a_later_scan_whose_list_is_smaller_but_not_one_with_new_items():
    first = finding("https://n/a", "Hidden menu items of Old not found on New", "Navigation Menu", "HIDDEN_MISSING", items=["Home", "Apps", "News"])
    accepted = {issue_key(first): {"title": "x"}}
    subset = finding("https://n/b", "Hidden menu items of Old not found on New", "Navigation Menu", "HIDDEN_MISSING", items=["Home", "News"])
    assert issue_key(subset) != issue_key(first) and is_accepted(subset, accepted)                      # fixed items do not bring it back
    assert build_triage([subset], 1, accepted)["issues"][0]["accepted"]
    grown = finding("https://n/c", "Hidden menu items of Old not found on New", "Navigation Menu", "HIDDEN_MISSING", items=["Home", "Apps", "Brand new"])
    issue = build_triage([grown], 1, accepted)["issues"][0]
    assert not is_accepted(grown, accepted) and not issue["accepted"]
    assert [i["accepted"] for i in issue["item_states"]] == [True, True, False]                          # only the new item stays visible
    assert covered_keys({"a|b|c": {}}) == {"a|b|c"}                                                      # ordinary keys add nothing

"""
Triage: collapses the raw element-level findings into a short, ranked list of distinct issues.

A single missing header link used to appear once per page and once per region (header / navigation / mobile menu).
Here every finding is grouped by its root cause (what is different, independent of page and region), so a reviewer
sees "Control 'Logout' missing - 6 pages" once, with all affected pages and screenshots attached.
"""

import re
from collections import defaultdict
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

SEV_RANK = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 1, "LOW": 2, "INFO": 3}
REGION_SUFFIX = re.compile(r"\s*\((?:header|navigation|footer|content|toolbar|dropdown menu|side drawer|dialog|button|form / table)[^)]*\)\s*$", re.I)
COUNT_PHRASE = re.compile(r"\d+\s+(?:item|row|label)\(s\)", re.I)

CATEGORY = {
    "Buttons & Controls": "Missing or changed elements", "Form Fields": "Missing or changed elements",
    "Dropdown Options": "Missing or changed elements", "Navigation Menu": "Menus & links", "Footer Links": "Menus & links",
    "Content Links": "Menus & links", "Headings": "Content", "Table Columns": "Tables & data", "Table Data": "Tables & data",
    "Sorting": "Tables & data", "Language": "Language", "Hover State": "Design & layout", "Layout / Position": "Design & layout",
    "Catalog Filters": "Applications catalog", "Applications Catalog Order": "Applications catalog",
    "Page Load": "Page availability", "Dropdown Menus": "Menus & links",
}
BLOCKING_STATUS = {"MISSING", "COLUMN_MISSING", "DIFFERENT", "LANGUAGE_MISMATCH"}

BUNDLE_LABEL = {
    ("Buttons & Controls", "MISSING"): "Buttons / links missing on the New portal",
    ("Buttons & Controls", "HIDDEN"): "Controls hidden on the New portal",
    ("Buttons & Controls", "HIDDEN_MISSING"): "Hidden menu items / widgets of Old not found on New (verify manually)",
    ("Navigation Menu", "HIDDEN_MISSING"): "Hidden menu items of Old not found on New (verify manually)",
    ("Footer Links", "HIDDEN_MISSING"): "Hidden footer items of Old not found on New (verify manually)",
    ("Content Links", "HIDDEN_MISSING"): "Hidden links of Old not found on New (verify manually)",
    ("Buttons & Controls", "DIFFERENT"): "Controls disabled on the New portal",
    ("Buttons & Controls", "RENAMED"): "Button / link wording changed (same target)",
    ("Form Fields", "MISSING"): "Form fields / dropdowns missing",
    ("Dropdown Options", "MISSING"): "Dropdown options missing",
    ("Dropdown Options", "ORDER_MISMATCH"): "Dropdown option order differs",
    ("Navigation Menu", "MISSING"): "Menu items missing", ("Navigation Menu", "ORDER_MISMATCH"): "Menu order differs",
    ("Navigation Menu", "RENAMED"): "Menu wording changed (same target)",
    ("Footer Links", "MISSING"): "Footer links missing", ("Footer Links", "ORDER_MISMATCH"): "Footer order differs",
    ("Footer Links", "RENAMED"): "Footer wording changed (same target)",
    ("Content Links", "MISSING"): "Content links missing", ("Content Links", "ORDER_MISMATCH"): "Content link order differs",
    ("Content Links", "RENAMED"): "Content link wording changed (same target)",
    ("Headings", "MISSING"): "Headings missing", ("Headings", "ORDER_MISMATCH"): "Heading order differs",
    ("Table Columns", "COLUMN_MISSING"): "Table columns missing", ("Table Columns", "ORDER_MISMATCH"): "Table column order differs",
    ("Table Data", "MISSING"): "Table rows missing", ("Table Data", "DIFFERENT"): "Table row count differs",
    ("Language", "LANGUAGE_MISMATCH"): "Text in the wrong language", ("Language", "DIFFERENT"): "Page language differs",
    ("Hover State", "HOVER_DIFFERENT"): "Hover colours differ (likely redesign)", ("Hover State", "HOVER_MISSING"): "Hover effect missing",
    ("Catalog Filters", "MISSING"): "Catalog filters missing", ("Catalog Filters", "DIFFERENT"): "Catalog filter results differ",
    ("Applications Catalog Order", "ORDER_MISMATCH"): "Application order differs",
    ("Sorting", "DIFFERENT"): "Column sorting behaves differently",
    ("Page Load", "BLOCKED"): "Pages that could not be compared",
    ("Layout / Position", "LAYOUT"): "Layout: component sits on a different side (pagination, search box, title...)",
    ("Layout / Position", "MISSING"): "Components (pagination / search / view switcher) not found on New",
    ("Dropdown Menus", "MISSING"): "Dropdown menu items missing (checked by opening the menus)",
    ("Dropdown Menus", "ORDER_MISMATCH"): "Dropdown menu item order differs",
    ("Dropdown Menus", "RENAMED"): "Dropdown menu wording changed (same target)",
    ("Dropdown Menus", "DIFFERENT"): "Dropdown menus that do not open or are empty on the New portal",
}


def bundle_label(area: str, status: str) -> str:
    return BUNDLE_LABEL.get((area, status)) or f"{area}: {status.replace('_', ' ').lower()}"


ITEM_KEY_STATUS = ("MISSING", "COLUMN_MISSING", "ADDED", "RENAMED", "HIDDEN_MISSING", "ORDER_MISMATCH")


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").lower())


def _item_token(status: str, item: str) -> str:
    """Page-independent identity of one list item ('position 3:' prefixes differ per page and are dropped)."""
    return _norm(re.sub(r"^position\s*#?\d+\s*:\s*", "", re.sub(r"^#\d+\s*:\s*", "", item)))


def base_key(f: Dict[str, Any]) -> str:
    """Identity of the *kind* of difference, without its list content (used for per-item 'expected')."""
    check = COUNT_PHRASE.sub("N item(s)", REGION_SUFFIX.sub("", f.get("check", "")))
    return f"{f['area']}|{f['status']}|{check}".lower()


def issue_key(f: Dict[str, Any]) -> str:
    """Page- and region-independent identity of one exact difference. Includes the actual list content, so 'order differs
    in the navigation' on one page is never confused with a different reordering elsewhere."""
    key = base_key(f)
    items = f.get("items") or []
    if items and f["status"] in ITEM_KEY_STATUS:
        key += "|" + ",".join(sorted({_item_token(f["status"], i) for i in items}))[:300]
    return key


def page_path(url: str) -> str:
    return (urlparse(url or "").path.rstrip("/").lower() or "/")


def page_key(key: str, url: str) -> str:
    return f"{key}@@{page_path(url)}"


def item_key(base: str, status: str, item: str) -> str:
    return f"{base}##{_item_token(status, item)}"


def kind_key(area: str, status: str) -> str:
    """Rule key: every difference of this kind (e.g. all 'Hover colours differ'), in every scan and every market."""
    return f"kind:{area}|{status}".lower()


_ITEM_STATUS_LOWER = {s.lower() for s in ITEM_KEY_STATUS}


def covered_keys(accepted: Any) -> set:
    """Everything the marked-expected entries cover. Marking a whole list issue also covers each of its items, so a later scan
    whose list is a subset (a few items fixed, or reordered) stays hidden instead of coming back under a new key."""
    keys = set(accepted or ())
    for k in list(keys):
        parts = k.split("|")
        if len(parts) == 4 and parts[1] in _ITEM_STATUS_LOWER and "@@" not in k and "##" not in k:
            tokens = parts[3].split(",")
            if len(parts[3]) >= 300:   # the key was cut off: the last token may be partial
                tokens = tokens[:-1]
            base = "|".join(parts[:3])
            keys.update(f"{base}##{t}" for t in tokens if t)
    return keys


def is_accepted(f: Dict[str, Any], accepted: Any) -> bool:
    """True when this finding was marked expected: exactly, for its page only, as a whole kind, or because every item in it was."""
    if not accepted:
        return False
    covered = accepted if isinstance(accepted, (set, frozenset)) else covered_keys(accepted)
    key = f.get("issue_key") or issue_key(f)
    if key in covered or page_key(key, f.get("page_new", "")) in covered or kind_key(f["area"], f["status"]) in covered:
        return True
    items = f.get("items") or []
    if items and f["status"] in ITEM_KEY_STATUS:
        base = base_key(f)
        return all(item_key(base, f["status"], i) in covered for i in items)
    return False


def _title(f: Dict[str, Any]) -> str:
    check = REGION_SUFFIX.sub("", f["check"])
    if f["area"] == "Buttons & Controls" and f["status"] == "MISSING":
        return check.replace("Control present in Old:", "Missing on New portal:")
    if f["status"] == "RENAMED":
        return f"{check} \u2014 {_short(f.get('items') or [], 3)}"
    return check


def _short(items: List[str], n: int) -> str:
    items = [i for i in items if i]
    return "; ".join(items[:n]) + (f" (+{len(items) - n} more)" if len(items) > n else "")


def _classify(f: Dict[str, Any]) -> str:
    if f["area"] in ("Hover State",) or f["status"] in ("LAYOUT", "RENAMED"):
        return "COSMETIC"
    if f["severity"] == "HIGH" and f["status"] in BLOCKING_STATUS:
        return "REGRESSION"
    return "REVIEW"


def build_triage(findings: List[Dict[str, Any]], pages_tested: int, accepted: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    accepted = accepted or {}
    groups: Dict[str, Dict[str, Any]] = {}
    for f in findings:
        if f["status"] == "ADDED":
            continue
        key = f["issue_key"] = issue_key(f)
        g = groups.get(key)
        if not g:
            g = groups[key] = {
                "key": key, "base_key": base_key(f), "title": _title(f), "area": f["area"], "category": CATEGORY.get(f["area"], "Other"),
                "status": f["status"], "severity": f["severity"], "class": _classify(f),
                "old_value": f["old_value"], "new_value": f["new_value"], "explanation": f["explanation"],
                "recommendation": f["recommendation"], "items": f.get("items") or [], "pages": [], "finding_ids": [],
                "bundle": bundle_label(f["area"], f["status"]),
            }
        if SEV_RANK.get(f["severity"], 9) < SEV_RANK.get(g["severity"], 9):
            g["severity"] = f["severity"]
        g["finding_ids"].append(f.get("id", ""))
        page = next((p for p in g["pages"] if p["page_new"] == f["page_new"]), None)
        if not page:
            page = {"page_old": f["page_old"], "page_new": f["page_new"], "evidence": f.get("evidence"), "marks": [],
                    "path": page_path(f["page_new"]), "accept_key": page_key(key, f["page_new"])}
            g["pages"].append(page)
        for m in f.get("marks") or []:
            if m not in page["marks"]:
                page["marks"].append(m)

    issues = list(groups.values())
    threshold = max(2, round(0.8 * max(pages_tested, 1)))
    covered = covered_keys(accepted)
    for g in issues:
        g["page_count"] = len(g["pages"])
        g["finding_count"] = len(g["finding_ids"])
        g["site_wide"] = g["page_count"] >= threshold
        g["kind_key"] = kind_key(g["area"], g["status"])
        whole = g["key"] in covered or g["kind_key"] in covered
        for p in g["pages"]:
            p["accepted"] = whole or p["accept_key"] in covered
        g["item_states"] = []
        if g["items"] and g["status"] in ITEM_KEY_STATUS:
            for it in g["items"]:
                k = item_key(g["base_key"], g["status"], it)
                g["item_states"].append({"text": it, "key": k, "accepted": whole or k in covered})
        all_pages = bool(g["pages"]) and all(p["accepted"] for p in g["pages"])
        all_items = bool(g["item_states"]) and all(i["accepted"] for i in g["item_states"])
        g["accepted"] = whole or all_pages or all_items
        g["partially_accepted"] = not g["accepted"] and (any(p["accepted"] for p in g["pages"]) or any(i["accepted"] for i in g["item_states"]))
        note_key = next((k for k in (g["key"], g["kind_key"]) if k in accepted), None) if whole else next((p["accept_key"] for p in g["pages"] if p["accepted"]), None)
        if g["accepted"] and note_key in accepted:
            g["accepted_note"] = accepted[note_key].get("note", "")
    issues.sort(key=lambda g: (g["accepted"], SEV_RANK.get(g["severity"], 9), 0 if g["class"] == "REGRESSION" else 1, -g["page_count"], g["title"]))
    for i, g in enumerate(issues, 1):
        g["id"] = f"ISS-{i:03d}"

    bundles = _bundles(issues, threshold)
    active = [g for g in issues if not g["accepted"]]
    by_cat: Dict[str, Dict[str, int]] = defaultdict(lambda: {"issues": 0, "findings": 0})
    for g in active:
        by_cat[g["category"]]["issues"] += 1
        by_cat[g["category"]]["findings"] += g["finding_count"]
    accepted_findings = sum(g["finding_count"] for g in issues if g["accepted"])
    return {
        "issues": issues,
        "bundles": bundles,
        "summary": {
            "headline": _headline(bundles),
            "raw_findings": sum(g["finding_count"] for g in issues),
            "distinct_issues": len(issues),
            "active_issues": len(active),
            "accepted_issues": len(issues) - len(active),
            "accepted_findings": accepted_findings,
            "regressions": sum(1 for g in active if g["class"] == "REGRESSION"),
            "design_changes": sum(1 for g in active if g["class"] == "COSMETIC"),
            "to_review": sum(1 for g in active if g["class"] == "REVIEW"),
            "site_wide": sum(1 for g in active if g["site_wide"]),
            "by_category": dict(sorted(by_cat.items(), key=lambda kv: -kv[1]["findings"])),
        },
    }


def _bundles(issues: List[Dict[str, Any]], threshold: int) -> List[Dict[str, Any]]:
    """Second level of grouping: many issues of the same kind (e.g. 31 missing links) become one reviewable theme."""
    groups: Dict[str, Dict[str, Any]] = {}
    for g in issues:
        b = groups.setdefault(g["bundle"], {
            "label": g["bundle"], "category": g["category"], "class": g["class"], "severity": g["severity"],
            "issue_ids": [], "issue_count": 0, "finding_count": 0, "pages": set(), "accepted_count": 0, "examples": []})
        if SEV_RANK.get(g["severity"], 9) < SEV_RANK.get(b["severity"], 9):
            b["severity"] = g["severity"]
        if g["class"] == "REGRESSION":
            b["class"] = "REGRESSION"
        b["issue_ids"].append(g["id"])
        b["issue_count"] += 1
        b["finding_count"] += g["finding_count"]
        b["pages"].update(p["page_new"] for p in g["pages"])
        b["accepted_count"] += 1 if g["accepted"] else 0
        if len(b["examples"]) < 4:
            b["examples"].append(g["title"].split(": ", 1)[-1][:60])
    out = []
    for b in groups.values():
        b["page_count"] = len(b["pages"])
        b["site_wide"] = b["page_count"] >= threshold
        b["all_accepted"] = b["accepted_count"] == b["issue_count"]
        del b["pages"]
        out.append(b)
    out.sort(key=lambda b: (b["all_accepted"], SEV_RANK.get(b["severity"], 9), 0 if b["class"] == "REGRESSION" else 1, -b["finding_count"]))
    return out


def _headline(bundles: List[Dict[str, Any]]) -> List[str]:
    lines = []
    for b in [b for b in bundles if not b["all_accepted"]][:6]:
        where = "on every page" if b["site_wide"] else f"on {b['page_count']} page(s)"
        lines.append(f"{b['label']}: {b['issue_count']} distinct item(s) {where} ({b['finding_count']} raw findings). e.g. {', '.join(b['examples'][:3])}")
    return lines

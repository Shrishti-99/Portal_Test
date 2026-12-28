import csv
import io
import zipfile
from pathlib import Path

import openpyxl
import pytest
from PIL import Image

from reports.exporter import build_csv, build_export, build_rows
from reports.triage import issue_key, kind_key


def _finding(check="Control present in Old: button 'Print page' (content)", fid="PAR-001", k="e:abc"):
    return {"id": fid, "page_old": "https://old/x", "page_new": "https://new/x", "area": "Buttons & Controls", "check": check,
            "severity": "HIGH", "status": "MISSING", "old_value": "Present", "new_value": "NOT FOUND", "explanation": "Print page is gone.",
            "recommendation": "Add it back.", "items": [], "marks": [{"side": "old", "k": k}],
            "evidence": {"old": "pair00_old.jpg", "new": "pair00_new.jpg"}}


def _report(extra_defects=()):
    mark = {"n": 1, "k": "e:abc", "label": "Print page", "note": "Missing on New portal", "found": True,
            "rect": {"x": 100, "y": 120, "w": 90, "h": 30}, "ctx": {"x": 0, "y": 30, "w": 620, "h": 240}, "lm": "main"}
    lm = {"main": {"x": 0, "y": 0, "w": 1366, "h": 900}}
    return {
        "run_id": "20260101-000000", "generated_at": "2026-01-01T10:00:00",
        "summary": {"old_portal_url": "https://old/", "new_portal_url": "https://new/", "deep_pages_tested": 1},
        "executive_summary": {"production_readiness": "NOT READY FOR PRODUCTION", "readiness_blockers": ["1 defect"], "limitations": []},
        "deep_parity_findings": [_finding()],
        "page_evidence": [{"old": "pair00_old.jpg", "new": "pair00_new.jpg", "old_clean": "pair00_old_clean.jpg", "new_clean": "pair00_new_clean.jpg",
                           "marks_old": [mark], "marks_new": [], "landmarks_old": lm, "landmarks_new": lm}],
        "defect_register": [
            {"defect_id": "PAR-001", "title": "parity", "category": "x", "severity": "CRITICAL"},   # parity rows come from the triage, not here
            *extra_defects],
    }


@pytest.fixture
def run_dir(tmp_path):
    ev = tmp_path / "evidence"
    ev.mkdir()
    for name in ("pair00_old.jpg", "pair00_new.jpg", "pair00_old_clean.jpg", "pair00_new_clean.jpg"):
        Image.new("RGB", (1366, 900), (250, 250, 250)).save(ev / name, "JPEG")
    return tmp_path


def _defect(i, title="Document Missing: dialog.php", url="NOT PRESENT"):
    return {"defect_id": f"DEF-{i:03d}", "title": title, "category": "Documents", "severity": "CRITICAL", "old_url": "https://old/d", "new_url": url,
            "expected": "available", "actual": "missing", "steps_to_reproduce": "1. open\\n2. look", "recommended_fix": "restore"}


def test_duplicate_non_parity_defects_become_one_row_and_parity_rows_are_not_duplicated():
    rep = _report([_defect(1, url="https://new/a"), _defect(2, url="https://new/b"), _defect(3, url="https://new/c"), _defect(4, title="Other")])
    rows = build_rows(rep, {})
    defects = [r for r in rows if r["ID"].startswith("DEF-")]
    assert [r["Pages affected"] for r in defects] == [3, 1]
    assert "https://new/b" in defects[0]["Affected page URLs"]
    assert [r["ID"] for r in rows if r["ID"].startswith("ISS-")] == ["ISS-001"]
    assert "PAR-001" not in [r["ID"] for r in rows]


def test_expected_differences_are_left_out_unless_requested():
    rep = _report()
    key = issue_key(_finding())
    assert [r["ID"] for r in build_rows(rep, {key: {}})] == []
    rows = build_rows(rep, {key: {}}, include_expected=True)
    assert [(r["ID"], r["Status"]) for r in rows] == [("ISS-001", "Expected difference")]


def test_a_whole_kind_marked_expected_never_reaches_the_tracker():
    rep = _report()
    assert [r["ID"] for r in build_rows(rep, {})] == ["ISS-001"]
    assert build_rows(rep, {kind_key("Buttons & Controls", "MISSING"): {}}) == []
    data, _, _ = build_export(rep, Path("."), "csv", False, {kind_key("Buttons & Controls", "MISSING"): {}})
    assert b"ISS-001" not in data


def test_priority_and_type_follow_the_severity_and_kind():
    row = build_rows(_report(), {})[0]
    assert row["Priority"].startswith("P1") and row["Type"] == "Likely regression" and row["Severity"] == "CRITICAL"
    assert row["Steps to reproduce"].startswith("1. Open the Old portal page: https://old/x")


def test_text_from_web_pages_can_never_become_a_spreadsheet_formula():
    rows = build_rows(_report([_defect(1, title="=HYPERLINK(\"http://evil\",\"x\")")]), {})
    text = build_csv(rows).decode("utf-8-sig")
    cells = [c for line in csv.reader(io.StringIO(text)) for c in line]
    assert "'=HYPERLINK(\"http://evil\",\"x\")" in " ".join(cells) or any(c.startswith("'=") for c in cells)
    assert not any(c.startswith("=HYPERLINK(\"http://evil") for c in cells)


def test_zip_contains_tracker_csv_html_and_a_real_screenshot_per_issue(run_dir):
    data, name, media = build_export(_report([_defect(1)]), run_dir, "zip", False, {})
    assert name == "issue-tracker-20260101-000000.zip" and media == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(data))
    assert {"issue_tracker.xlsx", "issue_tracker.html", "issues.csv", "README.txt", "screenshots/ISS-001.jpg"} <= set(z.namelist())
    shot = Image.open(io.BytesIO(z.read("screenshots/ISS-001.jpg")))
    assert shot.format == "JPEG" and shot.width > 1000
    rows = list(csv.reader(io.StringIO(z.read("issues.csv").decode("utf-8-sig"))))
    assert rows[0][0] == "ID" and any("screenshots/ISS-001.jpg" in c for r in rows[1:] for c in r)


def test_excel_tracker_has_the_screenshot_embedded_and_status_dropdown(run_dir):
    data, name, _ = build_export(_report([_defect(1)]), run_dir, "xlsx", False, {})
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws = wb["Issue tracker"]
    assert wb.sheetnames == ["Issue tracker", "Screenshots", "Summary"]
    assert [c.value for c in ws[1]][:3] == ["ID", "Status", "Priority"]
    assert len(ws._images) == 1                      # the issue's screenshot sits inside its row
    assert ws.auto_filter.ref and ws.freeze_panes == "D2"
    assert any("Open" in dv.formula1 for dv in ws.data_validations.dataValidation)


def test_excel_row_links_to_the_full_size_picture_and_back(run_dir):
    data, _, _ = build_export(_report([_defect(1)]), run_dir, "xlsx", False, {})
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws, big = wb["Issue tracker"], wb["Screenshots"]
    headers = [c.value for c in ws[1]]
    row = next(r for r in range(2, ws.max_row + 1) if ws.cell(row=r, column=1).value == "ISS-001")
    link = ws.cell(row=row, column=headers.index("Full-size image") + 1)
    assert link.value == "Open full size" and link.hyperlink.location == "'Screenshots'!A1"
    assert len(big._images) == 1 and big._images[0].width > 1000        # full resolution, not the row thumbnail
    assert ws._images[0].width <= 620 < big._images[0].width
    assert big["L1"].hyperlink.location == f"'Issue tracker'!A{row}"


def test_html_page_is_self_contained_with_open_copy_and_save(run_dir):
    data, name, media = build_export(_report([_defect(1)]), run_dir, "html", False, {})
    page = data.decode("utf-8")
    assert name.endswith(".html") and media.startswith("text/html")
    assert 'src="data:image/jpeg;base64,' in page and 'src="screenshots/' not in page
    assert "copyImg(this)" in page and "saveImg(this)" in page and "zoom(this)" in page


def test_issue_without_any_screenshot_still_exports(tmp_path):
    rep = _report()
    rep["page_evidence"] = []
    data, _, _ = build_export(rep, tmp_path, "csv", False, {})
    assert b"ISS-001" in data

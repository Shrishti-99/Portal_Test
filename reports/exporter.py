"""
Issue-tracker export for project managers.

Turns a saved run into:
  - issue_tracker.xlsx  : one row per issue, screenshot as a real picture in the row (full-size copy on its own sheet), status / priority dropdowns
  - issues.csv          : the same rows; the screenshot column holds the relative path of the image file
  - issue_tracker.html  : the same, as one self-contained page (screenshots embedded; open full size / copy / save buttons)
  - screenshots/*.jpg   : one Old-vs-New picture per issue with the differing element outlined and numbered

Every issue of the dashboard is included, plus the findings that are not part of the element-level parity checks
(missing applications, target-URL mismatches, runtime errors, documents). Differences marked "expected" are left out
unless asked for.
"""

import base64
import csv
import html
import io
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from reports.triage import build_triage

OLD_COLOR, NEW_COLOR = (229, 0, 43), (26, 156, 60)
CROP_W = 600
HEADERS = ["ID", "Status", "Priority", "Severity", "Type", "Category", "Title", "What is different", "Old portal", "New portal",
           "Pages affected", "Affected page URLs", "Steps to reproduce", "Recommended fix", "Screenshot", "Assignee", "Notes",
           "Found in run", "Run date"]
STATUSES = ["Open", "In progress", "Fixed", "Won't fix", "Expected difference"]
PRIORITIES = ["P1 - fix before release", "P2 - should fix", "P3 - minor / cosmetic"]
TYPE_LABEL = {"REGRESSION": "Likely regression", "REVIEW": "To review", "COSMETIC": "Cosmetic / layout", "DESIGN": "Cosmetic / layout"}

_FONT_CANDIDATES = ["/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc", "/Library/Fonts/Arial.ttf",
                    "C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
_FONT_BOLD_CANDIDATES = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "C:/Windows/Fonts/arialbd.ttf",
                         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    for path in (_FONT_BOLD_CANDIDATES if bold else []) + _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def _safe(text: Any) -> str:
    """Neutralise spreadsheet formula injection: text copied from a web page must never be evaluated as a formula."""
    t = "" if text is None else str(text)
    return "'" + t if t[:1] in ("=", "+", "-", "@") else t


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)[:60]


def _path(url: str) -> str:
    m = re.match(r"https?://[^/]+(/.*)?$", url or "")
    return (m.group(1) if m and m.group(1) else "/") if url else ""


# ---------------------------------------------------------------- screenshots
class _Images:
    """Opens the run's screenshots once."""

    def __init__(self, evidence_dir: Path):
        self.dir = evidence_dir
        self._cache: Dict[str, Optional[Image.Image]] = {}

    def get(self, name: Optional[str]) -> Optional[Image.Image]:
        if not name:
            return None
        if name not in self._cache:
            try:
                self._cache[name] = Image.open(self.dir / name).convert("RGB")
            except OSError:
                self._cache[name] = None
        return self._cache[name]


def _find_mark(pe: Dict[str, Any], side: str, k: str) -> Optional[Dict[str, Any]]:
    return next((m for m in pe.get("marks_" + side, []) if m["k"] == k and m.get("found")), None)


def _first_view(report: Dict[str, Any], issue: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Which part of which page to show for an issue (same logic as the dashboard's zoom view)."""
    by_old = {pe["old"]: pe for pe in report.get("page_evidence", [])}
    for page in issue.get("pages", []):
        pe = by_old.get((page.get("evidence") or {}).get("old"))
        if not pe:
            continue
        for ref in page.get("marks", []):
            mark = _find_mark(pe, ref["side"], ref["k"])
            if not mark:
                continue
            side, other = ref["side"], "new" if ref["side"] == "old" else "old"
            twin = _find_mark(pe, other, ref["k"])
            lm = mark.get("lm") or "main"
            mine, theirs = pe.get("landmarks_" + side, {}).get(lm), pe.get("landmarks_" + other, {}).get(lm)
            if twin:
                region_other = twin["ctx"]
            elif mine and theirs:
                region_other = {"x": max(0, theirs["x"] + mark["ctx"]["x"] - mine["x"]), "y": max(0, theirs["y"] + mark["ctx"]["y"] - mine["y"]),
                                "w": mark["ctx"]["w"], "h": mark["ctx"]["h"]}
            else:
                region_other = mark["ctx"]
            regions = {side: mark["ctx"], other: region_other}
            return {"pe": pe, "page": page, "regions": regions, "note": mark.get("note", "")}
        lm = {"Navigation Menu": "header", "Dropdown Menus": "header", "Footer Links": "footer"}.get(issue.get("area"), "main")
        regions = {}
        for side in ("old", "new"):
            r = pe.get("landmarks_" + side, {}).get(lm)
            regions[side] = {"x": r["x"], "y": r["y"], "w": r["w"], "h": min(r["h"], 900)} if r else {"x": 0, "y": 0, "w": 1100, "h": 700}
        return {"pe": pe, "page": page, "regions": regions, "note": "No element could be outlined for this difference; the related part of the page is shown."}
    return None


def _crop(images: _Images, pe: Dict[str, Any], side: str, region: Dict[str, Any], marks: List[Dict[str, Any]]) -> Optional[Image.Image]:
    img = images.get(pe.get(side + "_clean") or pe.get(side))
    if img is None:
        return None
    x0, y0 = max(0, int(region["x"])), max(0, int(region["y"]))
    x1, y1 = min(img.width, x0 + max(20, int(region["w"]))), min(img.height, y0 + max(20, int(region["h"])))
    if x1 - x0 < 10 or y1 - y0 < 10:
        return None
    out = img.crop((x0, y0, x1, y1))
    scale = CROP_W / out.width
    out = out.resize((CROP_W, max(1, int(out.height * scale))), Image.LANCZOS)
    if not pe.get(side + "_clean"):
        return out  # older run: the outlines are already part of the screenshot
    color = OLD_COLOR if side == "old" else NEW_COLOR
    draw = ImageDraw.Draw(out, "RGBA")
    badge_font = _font(15, bold=True)
    for m in marks:
        r = m["rect"]
        x, y, w, h = (r["x"] - x0) * scale, (r["y"] - y0) * scale, r["w"] * scale, r["h"] * scale
        if x + w < 0 or y + h < 0 or x > out.width or y > out.height:
            continue
        draw.rectangle([x - 3, y - 3, x + w + 3, y + h + 3], fill=color + (50,), outline=color + (255,), width=3)
        label = str(m["n"])
        bw = 26 + 7 * (len(label) - 1)
        bx, by = max(2, x - 14), max(2, y - 22)
        draw.rounded_rectangle([bx - 2, by - 2, bx + bw + 2, by + 24], radius=13, fill=(255, 255, 255, 255))
        draw.rounded_rectangle([bx, by, bx + bw, by + 20], radius=10, fill=color + (255,))
        draw.text((bx + bw / 2, by + 10), label, fill=(255, 255, 255), font=badge_font, anchor="mm")
    return out


def render_issue_image(report: Dict[str, Any], issue: Dict[str, Any], images: _Images) -> Optional[Image.Image]:
    view = _first_view(report, issue)
    if not view:
        return None
    pe, page = view["pe"], view["page"]
    drawn = {"old": [], "new": []}
    for ref in page.get("marks", []):   # every outlined element of this issue on that page
        m = _find_mark(pe, ref["side"], ref["k"])
        if m:
            drawn[ref["side"]].append(m)
    old_img = _crop(images, pe, "old", view["regions"]["old"], drawn["old"])
    new_img = _crop(images, pe, "new", view["regions"]["new"], drawn["new"])
    if old_img is None and new_img is None:
        return None
    blank = lambda ref: Image.new("RGB", (CROP_W, ref.height if ref else 200), (226, 232, 240))
    old_img, new_img = old_img or blank(new_img), new_img or blank(old_img)
    pad, head, label = 14, 74, 26
    height = head + label + max(old_img.height, new_img.height) + pad * 2
    width = CROP_W * 2 + pad * 3
    canvas = Image.new("RGB", (width, height), (255, 255, 255))
    d = ImageDraw.Draw(canvas)
    title = f"{issue.get('id', '')}  {issue.get('title', '')}"
    d.text((pad, 10), _clip(d, title, width - 2 * pad, _font(19, True)), fill=(15, 23, 42), font=_font(19, True))
    sub = f"{page.get('page_new', '')}   |   {view['note']}"
    d.text((pad, 42), _clip(d, sub, width - 2 * pad, _font(14)), fill=(71, 85, 105), font=_font(14))
    top = head
    for i, (name, color, im) in enumerate((("OLD", (108, 117, 125), old_img), ("NEW", (200, 16, 46), new_img))):
        x = pad + i * (CROP_W + pad)
        d.rectangle([x, top, x + 50, top + 20], fill=color)
        d.text((x + 25, top + 10), name, fill=(255, 255, 255), font=_font(13, True), anchor="mm")
        canvas.paste(im, (x, top + label))
        d.rectangle([x - 1, top + label - 1, x + im.width, top + label + im.height], outline=(203, 213, 225))
    return canvas


def _clip(draw: ImageDraw.ImageDraw, text: str, max_w: int, font: ImageFont.ImageFont) -> str:
    text = text or ""
    while len(text) > 6 and draw.textlength(text, font=font) > max_w:
        text = text[:-4] + "\u2026"
    return text


# ---------------------------------------------------------------- rows
def _priority(severity: str, kind: str) -> str:
    if kind in ("COSMETIC", "DESIGN") or severity in ("LOW", "INFO"):
        return PRIORITIES[2]
    return PRIORITIES[0] if severity in ("CRITICAL", "HIGH") and kind != "REVIEW" else PRIORITIES[1]


def _steps(old_urls: List[str], new_urls: List[str], what: str) -> str:
    lines = ["1. Open the Old portal page: " + (old_urls[0] if old_urls else "-"),
             "2. Open the New portal page: " + (new_urls[0] if new_urls else "-"),
             "3. Compare: " + what]
    if len(new_urls) > 1:
        lines.append(f"4. The same difference appears on {len(new_urls) - 1} more page(s) (see 'Affected page URLs').")
    return "\n".join(lines)


def build_rows(report: Dict[str, Any], accepted: Dict[str, Any], include_expected: bool = False) -> List[Dict[str, Any]]:
    """Tracker rows: first the non-parity defects (missing applications, URL mismatches, errors, documents), then every
    parity issue ranked as in the dashboard. `accepted` is applied fresh, so decisions made after the run are honoured."""
    summary = report.get("summary", {})
    findings = report.get("deep_parity_findings", [])
    triage = build_triage(findings, summary.get("deep_pages_tested", 0), accepted) if findings else report.get("triage", {"issues": []})
    run_id, run_date = report.get("run_id", ""), (report.get("generated_at") or "")[:10]
    rows: List[Dict[str, Any]] = []

    merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for d in report.get("defect_register", []):
        if str(d.get("defect_id", "")).startswith("PAR-"):
            continue
        sev = d.get("severity", "MEDIUM")
        key = (d.get("title", ""), d.get("category", ""))
        if key in merged:   # the same problem repeated (e.g. 30 identical document rows): one row, all URLs listed
            row = merged[key]
            row["Pages affected"] += 1
            urls = row["Affected page URLs"].split("\n")
            if d.get("new_url") and d["new_url"] not in urls and len(urls) < 25:
                row["Affected page URLs"] += "\n" + d["new_url"]
            continue
        rows.append({
            "ID": d["defect_id"], "Status": STATUSES[0], "Priority": _priority(sev, "REGRESSION"), "Severity": sev,
            "Type": "Likely regression", "Category": d.get("category", ""), "Title": d.get("title", ""),
            "What is different": f"Expected: {d.get('expected', '')}\nActual: {d.get('actual', '')}",
            "Old portal": d.get("expected", ""), "New portal": d.get("actual", ""), "Pages affected": 1,
            "Affected page URLs": d.get("new_url", ""), "Steps to reproduce": str(d.get("steps_to_reproduce", "")).replace("\\n", "\n"),
            "Recommended fix": d.get("recommended_fix", ""), "Screenshot": "", "Assignee": "", "Notes": "",
            "Found in run": run_id, "Run date": run_date, "_issue": None})
        merged[key] = rows[-1]

    for issue in triage.get("issues", []):
        if issue.get("accepted") and not include_expected:
            continue
        pages = issue.get("pages", [])
        new_urls = [p["page_new"] for p in pages if not p.get("accepted") or include_expected] or [p["page_new"] for p in pages]
        old_urls = [p["page_old"] for p in pages][: len(new_urls)] or [""]
        sev, kind = issue.get("severity", "MEDIUM"), issue.get("class", "REVIEW")
        what = issue.get("explanation", "")
        if issue.get("items"):
            what += "\nItems: " + "; ".join(issue["items"][:15]) + (f" (+{len(issue['items']) - 15} more)" if len(issue["items"]) > 15 else "")
        rows.append({
            "ID": issue["id"], "Status": STATUSES[4] if issue.get("accepted") else STATUSES[0], "Priority": _priority(sev, kind),
            "Severity": "CRITICAL" if sev == "HIGH" else sev, "Type": TYPE_LABEL.get(kind, kind), "Category": issue.get("category", ""),
            "Title": issue.get("title", ""), "What is different": what, "Old portal": issue.get("old_value", ""),
            "New portal": issue.get("new_value", ""), "Pages affected": len(new_urls),
            "Affected page URLs": "\n".join(new_urls[:25]) + (f"\n(+{len(new_urls) - 25} more)" if len(new_urls) > 25 else ""),
            "Steps to reproduce": _steps(old_urls, new_urls, issue.get("explanation", "")),
            "Recommended fix": issue.get("recommendation", ""), "Screenshot": "", "Assignee": "", "Notes": issue.get("accepted_note", ""),
            "Found in run": run_id, "Run date": run_date, "_issue": issue})
    return rows


def _attach_screenshots(report: Dict[str, Any], rows: List[Dict[str, Any]], evidence_dir: Path) -> Dict[str, bytes]:
    """Renders one picture per issue; returns {relative path: jpeg bytes} and fills the 'Screenshot' column."""
    images, files = _Images(evidence_dir), {}
    for row in rows:
        issue = row.get("_issue")
        if not issue:
            continue
        try:
            img = render_issue_image(report, issue, images)
        except Exception:
            img = None
        if img is None:
            continue
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        rel = f"screenshots/{_slug(row['ID'])}.jpg"
        files[rel] = buf.getvalue()
        row["Screenshot"] = rel
    return files


# ---------------------------------------------------------------- writers
def build_csv(rows: List[Dict[str, Any]]) -> bytes:
    out = io.StringIO()
    w = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writerow(HEADERS)
    for r in rows:
        cells = [_safe(r[h]) for h in HEADERS]
        if r["Screenshot"]:   # clickable in Excel / LibreOffice when the CSV is opened from the extracted package
            cells[HEADERS.index("Screenshot")] = f'=HYPERLINK("{r["Screenshot"]}","open screenshot")'
        w.writerow(cells)
    return ("\ufeff" + out.getvalue()).encode("utf-8")


def _thumbnail(data: bytes, width: int = 620, max_height: int = 540) -> Tuple[bytes, int, int]:
    """Smaller copy for the tracker row (the full-size picture lives on the 'Screenshots' sheet)."""
    im = Image.open(io.BytesIO(data)).convert("RGB")
    scale = min(1.0, width / im.width, max_height / im.height)
    if scale < 1:
        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue(), im.width, im.height


def build_xlsx(report: Dict[str, Any], rows: List[Dict[str, Any]], files: Dict[str, bytes]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XlImage
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
    from openpyxl.worksheet.hyperlink import Hyperlink

    wb = Workbook()
    ws = wb.active
    ws.title = "Issue tracker"
    link_font = Font(color="0563C1", underline="single")
    headers = HEADERS[:HEADERS.index("Screenshot") + 1] + ["Full-size image"] + HEADERS[HEADERS.index("Screenshot") + 1:]
    widths = {"ID": 11, "Status": 17, "Priority": 22, "Severity": 11, "Type": 17, "Category": 22, "Title": 44, "What is different": 58,
              "Old portal": 26, "New portal": 26, "Pages affected": 9, "Affected page URLs": 44, "Steps to reproduce": 52,
              "Recommended fix": 40, "Screenshot": 90, "Full-size image": 16, "Assignee": 16, "Notes": 28, "Found in run": 16, "Run date": 12}
    head_fill = PatternFill("solid", fgColor="1F2937")
    thin = Side(style="thin", color="D1D5DB")
    ws.append(headers)
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=c)
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), head_fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(c)].width = widths[h]
    ws.row_dimensions[1].height = 24
    sev_fill = {"CRITICAL": "FECACA", "HIGH": "FECACA", "MEDIUM": "FDE68A", "LOW": "BAE6FD", "INFO": "E5E7EB"}
    shot_col = headers.index("Screenshot") + 1
    full_col = headers.index("Full-size image") + 1
    full_sheet = wb.create_sheet("Screenshots") if any(files.get(r["Screenshot"]) for r in rows) else None
    next_full_row = 1
    for r, row in enumerate(rows, 2):
        ws.append([_safe(row.get(h, "")) if h != "Full-size image" else None for h in headers])
        for c in range(1, len(headers) + 1):
            cell = ws.cell(row=r, column=c)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = Border(top=thin, bottom=thin, left=thin, right=thin)
        ws.cell(row=r, column=headers.index("Severity") + 1).fill = PatternFill("solid", fgColor=sev_fill.get(row["Severity"], "FFFFFF"))
        height = 90
        data = files.get(row["Screenshot"])
        if data and full_sheet is not None:
            thumb, tw, th = _thumbnail(data)
            xl = XlImage(io.BytesIO(thumb))
            xl.width, xl.height = tw, th
            ws.add_image(xl, f"{get_column_letter(shot_col)}{r}")   # a real picture: click it to select, Ctrl+C to copy
            height = max(height, th * 0.75 + 6)
            ws.cell(row=r, column=shot_col).value = None

            # the full-size copy sits on its own sheet, reachable from the row (and back again)
            full = Image.open(io.BytesIO(data))
            title_cell = full_sheet.cell(row=next_full_row, column=1, value=_safe(f"{row['ID']}  {row['Title']}")[:200])
            title_cell.font = Font(bold=True, size=12)
            back = full_sheet.cell(row=next_full_row, column=12, value="back to tracker row")
            back.hyperlink = Hyperlink(ref=back.coordinate, location=f"'Issue tracker'!A{r}", display="back to tracker row")
            back.font = link_font
            big = XlImage(io.BytesIO(data))
            big.width, big.height = full.width, full.height
            full_sheet.add_image(big, f"A{next_full_row + 1}")
            link = ws.cell(row=r, column=full_col, value="Open full size")
            link.hyperlink = Hyperlink(ref=link.coordinate, location=f"'Screenshots'!A{next_full_row}", display="Open full size")
            link.font = link_font
            next_full_row += 3 + -(-full.height // 20)
        ws.row_dimensions[r].height = min(409, height)
    if full_sheet is not None:
        full_sheet.column_dimensions["A"].width = 40
        full_sheet.sheet_view.zoomScale = 70
    last = max(2, len(rows) + 1)
    ws.freeze_panes = "D2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{last}"
    dv_status = DataValidation(type="list", formula1='"' + ",".join(STATUSES) + '"', allow_blank=True)
    dv_prio = DataValidation(type="list", formula1='"' + ",".join(PRIORITIES) + '"', allow_blank=True)
    ws.add_data_validation(dv_status); ws.add_data_validation(dv_prio)
    dv_status.add(f"B2:B{last}"); dv_prio.add(f"C2:C{last}")

    s = wb.create_sheet("Summary")
    es, summ = report.get("executive_summary", {}), report.get("summary", {})
    by_sev: Dict[str, int] = {}
    for row in rows:
        by_sev[row["Severity"]] = by_sev.get(row["Severity"], 0) + 1
    lines = [("Regression test summary", None), ("Old portal", summ.get("old_portal_url")), ("New portal", summ.get("new_portal_url")),
             ("Run", f"{report.get('run_id')}  ({report.get('generated_at', '')})"),
             ("Production readiness", es.get("production_readiness")), ("Issues in this tracker", len(rows)), ("", None)]
    lines += [(f"{k.title()} issues", v) for k, v in sorted(by_sev.items())] + [("", None), ("Why not ready", None)]
    lines += [("  - " + b, None) for b in es.get("readiness_blockers", [])] + [("", None), ("Coverage notes", None)]
    lines += [("  - " + b, None) for b in es.get("limitations", [])]
    for label, value in lines:
        s.append([_safe(label), _safe(value) if value is not None else None])
    s["A1"].font = Font(bold=True, size=15)
    for cell in ("A5", "A9"):
        s[cell].font = Font(bold=True)
    s.column_dimensions["A"].width = 110
    s.column_dimensions["B"].width = 70
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


_HTML_CSS = """body{font:14px/1.45 Arial,sans-serif;margin:24px;color:#0f172a}h1{margin:0 0 4px}table{border-collapse:collapse;width:100%}
td{border:1px solid #d1d5db;padding:10px;vertical-align:top}tr:nth-child(even){background:#f8fafc}
.b{color:#fff;padding:1px 7px;border-radius:9px;font-size:12px}.m{color:#475569}.fix{color:#166534}
td:first-child{width:130px}td:last-child{width:660px}
.sum{background:#fef2f2;border:1px solid #fecaca;padding:10px 14px;border-radius:6px;margin:12px 0}
.shot{max-width:640px;width:100%;border:1px solid #cbd5e1;cursor:zoom-in;display:block}
.acts{margin-top:6px;display:flex;gap:6px;flex-wrap:wrap}.acts button{border:1px solid #94a3b8;background:#fff;border-radius:4px;padding:3px 10px;cursor:pointer;font-size:12px}
.acts button:hover{background:#f1f5f9}.msg{font-size:12px;color:#166534;align-self:center}
#lb{display:none;position:fixed;inset:0;background:rgba(15,23,42,.92);z-index:9;overflow:auto;padding:20px}
#lb img{display:block;margin:0 auto;max-width:none;background:#fff;cursor:zoom-out}
#lb .bar{position:sticky;top:0;text-align:center;margin-bottom:10px}#lb .bar button{margin:0 4px;padding:5px 14px;border-radius:4px;border:0;cursor:pointer}"""

_HTML_JS = """
var lb=document.getElementById('lb'),lbImg=lb.querySelector('img');
function zoom(img){lbImg.src=img.src;lbImg.dataset.name=img.dataset.name||'screenshot';lb.style.display='block';}
function closeLb(){lb.style.display='none';}
document.addEventListener('keydown',function(e){if(e.key==='Escape')closeLb();});
lbImg.onclick=closeLb;
function say(el,t){var m=el.parentNode.querySelector('.msg')||document.createElement('span');m.className='msg';m.textContent=t;el.parentNode.appendChild(m);setTimeout(function(){m.textContent='';},4000);}
function asPng(img,cb){var c=document.createElement('canvas');c.width=img.naturalWidth;c.height=img.naturalHeight;c.getContext('2d').drawImage(img,0,0);c.toBlob(cb,'image/png');}
function copyImg(btn,fromLb){var img=fromLb?lbImg:btn.closest('td').querySelector('.shot');
  asPng(img,function(b){try{navigator.clipboard.write([new ClipboardItem({'image/png':b})]).then(function(){say(btn,'Copied - paste it into the tracker');},function(){say(btn,'Copy blocked: right-click the picture and choose Copy image');});}
  catch(e){say(btn,'Copy blocked: right-click the picture and choose Copy image');}});}
function saveImg(btn,fromLb){var img=fromLb?lbImg:btn.closest('td').querySelector('.shot');
  asPng(img,function(b){var a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=(img.dataset.name||'screenshot')+'.png';document.body.appendChild(a);a.click();a.remove();});}
"""


def build_html(report: Dict[str, Any], rows: List[Dict[str, Any]], files: Optional[Dict[str, bytes]] = None) -> bytes:
    """One self-contained page: the screenshots are embedded, so the file works wherever it is saved or sent."""
    esc = lambda v: html.escape("" if v is None else str(v)).replace("\n", "<br>")
    files = files or {}
    es, summ = report.get("executive_summary", {}), report.get("summary", {})
    sev_cls = {"CRITICAL": "#dc2626", "HIGH": "#dc2626", "MEDIUM": "#d97706", "LOW": "#0284c7", "INFO": "#6b7280"}
    body = []
    for r in rows:
        data = files.get(r["Screenshot"])
        shot = ""
        if data:
            src = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
            shot = (f'<img class="shot" src="{src}" alt="Screenshot {esc(r["ID"])}" data-name="{esc(_slug(r["ID"]))}" onclick="zoom(this)" title="Click to open full size">'
                    '<div class="acts"><button onclick="zoom(this.closest(\'td\').querySelector(\'.shot\'))">Open full size</button>'
                    '<button onclick="copyImg(this)">Copy image</button><button onclick="saveImg(this)">Save image</button></div>')
        body.append(f"""<tr><td><b>{esc(r['ID'])}</b><br><span class="b" style="background:{sev_cls.get(r['Severity'], '#6b7280')}">{esc(r['Severity'])}</span><br><small>{esc(r['Priority'])}</small><br><small>{esc(r['Status'])}</small></td>
<td><b>{esc(r['Title'])}</b><br><small class="m">{esc(r['Type'])} &middot; {esc(r['Category'])} &middot; {esc(r['Pages affected'])} page(s)</small><p>{esc(r['What is different'])}</p>
<details><summary>Steps to reproduce / pages</summary><p>{esc(r['Steps to reproduce'])}</p><p><small>{esc(r['Affected page URLs'])}</small></p></details>
<p class="fix"><b>Fix:</b> {esc(r['Recommended fix'])}</p></td><td>{shot}</td></tr>""")
    doc = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
           f'<title>Issue tracker - run {esc(report.get("run_id"))}</title><style>{_HTML_CSS}</style></head><body>'
           '<h1>Regression test &ndash; issue tracker</h1>'
           f'<div>Old: {esc(summ.get("old_portal_url"))} &nbsp; New: {esc(summ.get("new_portal_url"))} &nbsp; Run {esc(report.get("run_id"))}</div>'
           f'<div class="sum"><b>{esc(es.get("production_readiness"))}</b> &middot; {len(rows)} issue(s)'
           f'<ul>{"".join("<li>" + esc(b) + "</li>" for b in es.get("readiness_blockers", []))}</ul></div>'
           f'<table>{"".join(body)}</table>'
           '<div id="lb"><div class="bar"><button onclick="copyImg(this,true)">Copy image</button><button onclick="saveImg(this,true)">Save image</button>'
           '<button onclick="closeLb()">Close (Esc)</button></div><img alt="Full-size screenshot"></div>'
           f'<script>{_HTML_JS}</script></body></html>')
    return doc.encode("utf-8")


_README = """Issue tracker export
====================
issue_tracker.xlsx   Excel tracker: one row per issue with the screenshot as a real picture (click it, Ctrl+C to copy).
                     "Open full size" in each row jumps to the full-size picture on the 'Screenshots' sheet.
                     Status and Priority have dropdowns; Assignee and Notes are free for your team. Use the filter buttons.
issue_tracker.html   The same list as one self-contained web page: screenshots are inside the file. Click a picture to open it
                     full size; use Copy image / Save image, or right-click the picture and choose Copy image.
issues.csv           The same rows as plain CSV (UTF-8). The Screenshot column links to the picture in screenshots/ when the
                     CSV is opened from this extracted folder.
screenshots/         One Old-vs-New picture per issue (JPEG, full size); the differing element is outlined and numbered
                     (red = Old, green = New). Open, copy or attach them directly.

Priority: P1 = fix before release (likely regression), P2 = should fix / to review, P3 = minor or cosmetic.
"""


def build_export(report: Dict[str, Any], run_dir: Path, fmt: str = "zip", include_expected: bool = False,
                 accepted: Optional[Dict[str, Any]] = None) -> Tuple[bytes, str, str]:
    """Returns (file bytes, file name, media type). fmt: zip | xlsx | csv | html."""
    rows = build_rows(report, accepted or {}, include_expected)
    run_id = report.get("run_id", "run")
    files = _attach_screenshots(report, rows, run_dir / "evidence") if fmt in ("zip", "xlsx", "html") else {}
    if fmt == "csv":
        return build_csv(rows), f"issues-{run_id}.csv", "text/csv; charset=utf-8"
    if fmt == "xlsx":
        return build_xlsx(report, rows, files), f"issue-tracker-{run_id}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if fmt == "html":
        return build_html(report, rows, files), f"issue-tracker-{run_id}.html", "text/html; charset=utf-8"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("issue_tracker.xlsx", build_xlsx(report, rows, files))
        z.writestr("issue_tracker.html", build_html(report, rows, files))
        z.writestr("issues.csv", build_csv(rows))
        z.writestr("README.txt", _README)
        for rel, data in files.items():
            z.writestr(rel, data)
    return buf.getvalue(), f"issue-tracker-{run_id}.zip", "application/zip"


if __name__ == "__main__":
    import json
    if len(sys.argv) < 2:
        sys.exit("usage: python -m reports.exporter <run_id> [zip|xlsx|csv|html] [output file]")
    from core.accepted import load_accepted
    from core.run_store import load_report, run_dir
    rid, fmt = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "zip")
    rep = load_report(rid)
    if not rep:
        sys.exit(f"unknown run {rid}")
    data, name, _ = build_export(rep, run_dir(rid), fmt, False, load_accepted())
    target = Path(sys.argv[3]) if len(sys.argv) > 3 else Path(name)
    target.write_bytes(data)
    print(f"written {target} ({len(data) / 1024:.0f} KB)")

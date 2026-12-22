"""Exports of a configuration run: JSON (raw report), CSV (one row per changed field) and a self-contained HTML report
with the evidence screenshots embedded (open it in a browser and print to PDF if needed)."""

import base64
import csv
import html
import io
from pathlib import Path
from typing import Any, Dict, List

TAG_LABEL = {"old": "Old portal", "new": "New portal (before)", "before_save": "New portal (filled in)",
             "after": "New portal (after, re-read)", "after_rollback": "After rollback"}
TAG_ORDER = ["old", "new", "before_save", "after", "after_rollback"]
STATUS_CLASS = {"APPLIED": "ok", "ALREADY_OK": "ok", "PLANNED": "warn", "REVIEW": "human", "MANUAL": "human",
                "BLOCKED": "bad", "FAILED": "bad", "SKIPPED": "muted", "NOT_RUN": "muted", "INTERRUPTED": "muted"}
MAX_IMAGE_BYTES = 1_500_000


def _cell(value: Any) -> str:
    """Neutralises spreadsheet formula injection."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def report_to_csv(report: Dict[str, Any]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["SOP", "Step", "Status", "Target", "Field", "Before", "After", "Result", "Message"])
    for item in report.get("items", []):
        base = [item.get("sop"), item.get("title"), item.get("status"), item.get("target")]
        fields = item.get("fields") or []
        if fields:
            for f in fields:
                writer.writerow([_cell(x) for x in base + [f.get("name"), f.get("before"), f.get("desired"), f.get("status"), item.get("message")]])
        else:
            writer.writerow([_cell(x) for x in base + ["", "", "", "", item.get("message")]])
    return out.getvalue()


def _img(evidence_dir: Path, name: str) -> str:
    path = evidence_dir / name
    try:
        if not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES or path.parent != evidence_dir:
            return ""
        data = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError:
        return ""
    return f'<img alt="{html.escape(name)}" src="data:image/jpeg;base64,{data}">'


def _details(item: Dict[str, Any]) -> str:
    d = item.get("details") or {}
    parts: List[str] = []
    for key, label in (("missing_in_new", "Missing in new"), ("extra_in_new", "Only in new"), ("ambiguous", "Ambiguous"),
                       ("missing_modules", "Backend modules missing in new"), ("unmapped", "Not mapped")):
        if d.get(key):
            parts.append(f"<div><b>{label}:</b> {html.escape(', '.join(map(str, d[key])))}</div>")
    if d.get("rows"):
        rows = "".join(f"<tr><td>{html.escape(str(r['module']))}</td><td>{html.escape(str(r['old']))}</td><td>{html.escape(str(r['new']))}</td>"
                       f"<td>{html.escape(str(r['status']))}</td></tr>" for r in d["rows"])
        parts.append(f"<table class='t'><tr><th>Collection</th><th>Old</th><th>New</th><th></th></tr>{rows}</table>")
    return "".join(parts)


def report_to_html(report: Dict[str, Any], evidence_dir: Path) -> str:
    e = html.escape
    tiles = report.get("tiles", {})
    tile_html = "".join(
        f"<div class='tile'><div class='n'>{tiles.get(k, 0)}</div><div>{label}</div></div>"
        for k, label in (("applied", "Applied and verified"), ("planned", "Planned (not saved)"), ("already_ok", "Already correct"),
                         ("needs_human", "Needs a human"), ("problems", "Failed / blocked / skipped")))
    sections = []
    for item in report.get("items", []):
        cls = STATUS_CLASS.get(item.get("status"), "muted")
        field_rows = "".join(
            f"<tr><td>{e(str(f.get('name')))}</td><td class='old'>{e(str(f.get('before')))}</td>"
            f"<td class='new'>{e(str(f.get('desired')))}</td><td>{e(str(f.get('status')))}</td></tr>" for f in item.get("fields", []))
        fields = f"<table class='t'><tr><th>Field</th><th>Before</th><th>After</th><th></th></tr>{field_rows}</table>" if field_rows else ""
        ev = item.get("evidence") or {}
        shots = "".join(
            f"<figure><figcaption>{e(TAG_LABEL.get(t, t))}</figcaption>{_img(evidence_dir, ev[t])}</figure>"
            for t in TAG_ORDER if t in ev)
        instr = f"<p class='instr'>{e(item['instructions'])}</p>" if item.get("instructions") else ""
        sections.append(
            f"<section class='item {cls}'><h3><span class='sop'>SOP {e(str(item.get('sop')))}</span> {e(str(item.get('title')))} "
            f"<span class='badge {cls}'>{e(str(item.get('status')))}</span></h3>"
            f"<p>{e(str(item.get('message') or ''))}</p>{instr}{_details(item)}{fields}<div class='shots'>{shots}</div></section>")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Portal configuration report {e(str(report.get('run_id')))}</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;color:#1f2937;margin:24px;max-width:1200px}} h1{{margin-bottom:4px}} .meta{{color:#64748b;font-size:13px}}
.tiles{{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}} .tile{{border:1px solid #e2e8f0;border-radius:8px;padding:10px 16px;min-width:150px}} .tile .n{{font-size:28px;font-weight:800}}
.verdict{{font-weight:700;margin:8px 0 16px}} .item{{border-left:5px solid #94a3b8;border-radius:6px;background:#f8fafc;margin:12px 0;padding:8px 16px;page-break-inside:avoid}}
.item.ok{{border-color:#198754}} .item.warn{{border-color:#f59f00}} .item.bad{{border-color:#dc3545}} .item.human{{border-color:#6f42c1}}
.badge{{font-size:12px;padding:2px 8px;border-radius:10px;background:#e2e8f0;margin-left:8px}} .sop{{background:#111827;color:#fff;font-size:12px;padding:2px 8px;border-radius:4px}}
.t{{border-collapse:collapse;margin:6px 0;font-size:13px}} .t td,.t th{{border:1px solid #cbd5e1;padding:3px 8px;text-align:left;word-break:break-all}} .old{{background:#fee2e2}} .new{{background:#dcfce7}}
.shots{{display:flex;gap:12px;flex-wrap:wrap}} figure{{margin:6px 0;max-width:48%}} figure img{{max-width:100%;border:1px solid #cbd5e1}} figcaption{{font-size:12px;color:#64748b}}
.instr{{color:#4c1d95;font-size:13px}}
</style></head><body>
<h1>Portal configuration report</h1>
<div class="meta">Run {e(str(report.get('run_id')))} &middot; {e(str(report.get('generated_at')))} &middot; mode {e(str(report.get('mode')))} &middot; market {e(str(report.get('market')))}<br>
Old: {e(str(report.get('old_portal_url')))} (backend {e(str(report.get('old_backend_url')))})<br>
New: {e(str(report.get('new_portal_url')))} (backend {e(str(report.get('new_backend_url')))})</div>
<div class="verdict">{e(str(report.get('verdict')))}</div>
<div class="tiles">{tile_html}</div>
{''.join(sections)}
</body></html>"""

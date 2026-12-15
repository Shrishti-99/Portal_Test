"""
Deep Parity Engine
Element-level, order-aware comparison of mapped Old/New pages, including content inside iframes:
- Every button / icon button (e.g. Refresh), tab, link-button: presence, visibility, enabled state
- Table columns: missing / added / re-ordered / sortable-lost, row count, missing rows, row order
- Form fields and dropdown options (ordered)
- Navigation, content links, headings, footer links: missing + order
- Interactive checks: column sorting (asc/desc) and refresh buttons executed on BOTH portals
Every finding carries old/new values as evidence. Nothing is reported as PASS without being executed.
"""

import difflib
import re
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Tuple

from playwright.async_api import Page

from core.visual_language import check_hover, check_language
MAX_LIST = 400

EXTRACT_JS = r'''() => {
  const ICONS = {
    refresh:'refresh', sync:'refresh', reload:'refresh', clockwise:'refresh', repeat:'refresh', redo:'refresh', rotate:'refresh', arrows:'refresh',
    search:'search', magnifying:'search', magnifier:'search',
    download:'download', upload:'upload',
    trash:'delete', delete:'delete', bin:'delete', xmark:'close', close:'close', times:'close',
    plus:'add', add:'add', pencil:'edit', edit:'edit', pen:'edit',
    filter:'filter', funnel:'filter', sort:'sort', list:'list', grid:'grid', home:'home', house:'home',
    copy:'copy', clone:'copy', print:'print', eye:'preview', preview:'preview', folder:'folder',
    cog:'settings', gear:'settings', settings:'settings', info:'info', undo:'back', back:'back'
  };
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const visible = e => {
    if (!e || !e.getClientRects || !e.getClientRects().length) return false;
    const cs = getComputedStyle(e);
    return cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0';
  };
  const clsOf = n => {
    const c = n.className;
    const s = typeof c === 'string' ? c : ((c && c.baseVal) || '');
    return (s + ' ' + ((n.getAttribute && (n.getAttribute('xlink:href') || n.getAttribute('href') || n.getAttribute('src'))) || '')).toLowerCase();
  };
  const iconOf = e => {
    const nodes = Array.from(e.querySelectorAll('i,svg,use,img,span[class*="icon"],span[class*="fa"]')).slice(0, 6);
    if (['I', 'SVG', 'SPAN'].includes(e.tagName.toUpperCase())) nodes.unshift(e);
    for (const n of nodes) {
      for (const t of clsOf(n).split(/[^a-z0-9]+/)) { if (ICONS[t]) return ICONS[t]; }
    }
    return '';
  };
  const labelOf = e => norm(e.innerText || e.textContent) || e.getAttribute('aria-label') || e.getAttribute('title') ||
    e.getAttribute('data-bs-original-title') || e.getAttribute('data-original-title') || e.value || '';
  const regionOf = e => {
    if (e.closest('header,#header,.header')) return 'header';
    if (e.closest('nav,.navbar,.mod_navigation')) return 'navigation';
    if (e.closest('footer,#footer,.footer')) return 'footer';
    if (e.closest('[class*="toolbar"],[class*="filter"],[class*="actions"]')) return 'toolbar';
    return 'content';
  };

  const seen = new Set();
  const controls = [];
  const csel = 'button, input[type=submit], input[type=button], input[type=reset], [role=button], [role=tab], .btn, a[class*="btn"], a[class*="button"], [data-bs-toggle], [data-toggle], [data-filter], a[title], i[title], span[title][role]';
  document.querySelectorAll(csel).forEach(e => {
    if (seen.has(e)) return;
    seen.add(e);
    const tag = e.tagName.toLowerCase();
    controls.push({
      kind: tag === 'a' ? 'link-button' : (e.getAttribute('role') || tag),
      label: norm(labelOf(e)).slice(0, 120),
      icon: iconOf(e),
      visible: visible(e),
      disabled: !!e.disabled || e.getAttribute('aria-disabled') === 'true' || /\bdisabled\b/.test(e.className || ''),
      region: regionOf(e)
    });
  });

  const fields = [];
  document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]), select, textarea').forEach(e => {
    const tag = e.tagName.toLowerCase();
    const lab = (e.labels && e.labels[0] ? norm(e.labels[0].innerText) : '') || e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.getAttribute('title') || '';
    fields.push({
      kind: tag === 'input' ? (e.type || 'text') : tag,
      label: norm(lab).slice(0, 120),
      options: tag === 'select' ? Array.from(e.options).map(o => norm(o.textContent)) : [],
      visible: visible(e)
    });
  });

  const tables = [];
  Array.from(document.querySelectorAll('table, [role=table], [role=grid]')).forEach((t, idx) => {
    let ths = Array.from(t.querySelectorAll('thead th, thead td, [role=columnheader]'));
    if (!ths.length) {
      const r = t.querySelector('tr');
      if (r && r.querySelector('th')) ths = Array.from(r.querySelectorAll('th'));
    }
    const headers = ths.map(h => ({
      text: norm(h.innerText || h.textContent) || h.getAttribute('aria-label') || h.getAttribute('title') || '',
      sortable: !!(h.getAttribute('aria-sort') || h.querySelector('a,button') || /sort/i.test(h.className || '') || h.onclick),
      icon: iconOf(h)
    }));
    const rowEls = Array.from(t.querySelectorAll('tr, [role=row]')).filter(r => r.querySelector('td,[role=cell],[role=gridcell]'));
    const rows = rowEls.slice(0, 300).map(r => Array.from(r.querySelectorAll('td,[role=cell],[role=gridcell]')).slice(0, 10).map(c => norm(c.innerText || c.textContent).slice(0, 80)));
    if (headers.length || rowEls.length) {
      tables.push({ index: idx, headers, row_count: rowEls.length, rows, visible: visible(t) });
    }
  });

  const dedupe = arr => { const s = new Set(); return arr.filter(x => { const k = x.text + '|' + (x.href || ''); if (s.has(k)) return false; s.add(k); return true; }); };
  const linkText = a => norm(a.innerText || a.textContent) || a.getAttribute('aria-label') || a.getAttribute('title') || '';
  const navigation = dedupe(Array.from(document.querySelectorAll('nav a, .mod_navigation a, .navbar a, header a, .dropdown-menu a'))
    .map(a => ({ text: linkText(a), visible: visible(a) })).filter(x => x.text));
  const footer = dedupe(Array.from(document.querySelectorAll('footer a, #footer a'))
    .map(a => ({ text: linkText(a), visible: visible(a) })).filter(x => x.text));
  const mainEl = document.querySelector('main, #main, .main, [role=main]') || document.body;
  const content_links = dedupe(Array.from(mainEl.querySelectorAll('a[href]'))
    .filter(a => !a.closest('nav,header,footer,.navbar,.mod_navigation,#header,#footer'))
    .map(a => ({ text: linkText(a), visible: visible(a) })).filter(x => x.text));
  const headings = Array.from(mainEl.querySelectorAll('h1,h2,h3,h4')).map(h => ({ text: norm(h.innerText || h.textContent), visible: visible(h) })).filter(x => x.text);

  return { controls, fields, tables, navigation, footer, content_links, headings };
}'''

LIST_KEYS = ("controls", "fields", "tables", "navigation", "footer", "content_links", "headings")


def _n(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").lower())


def _sem(ctrl: Dict[str, Any]) -> str:
    if ctrl.get("icon"):
        return ctrl["icon"]
    low = (ctrl.get("label") or "").lower()
    if "refresh" in low or "reload" in low:
        return "refresh"
    return ""


def _short(items: List[str], limit: int = 12) -> str:
    items = [i for i in items if i]
    extra = len(items) - limit
    text = "; ".join(items[:limit])
    return text + (f"; ... (+{extra} more)" if extra > 0 else "")


def _lcs_len(a: List[str], b: List[str]) -> int:
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def _with_occurrence(norms: List[str]) -> List[str]:
    seen: Counter = Counter()
    out = []
    for n in norms:
        seen[n] += 1
        out.append(f"{n}#{seen[n]}")
    return out


def compare_order(old_labels: List[str], new_labels: List[str]) -> Dict[str, Any]:
    """Compares missing items, additions and relative ordering of the items common to both lists."""
    old_keys = _with_occurrence([_n(x) for x in old_labels])
    new_keys = _with_occurrence([_n(x) for x in new_labels])
    new_set, old_set = set(new_keys), set(old_keys)

    missing = [old_labels[i] for i, k in enumerate(old_keys) if k not in new_set]
    added = [new_labels[i] for i, k in enumerate(new_keys) if k not in old_set]

    old_common = [(k, old_labels[i]) for i, k in enumerate(old_keys) if k in new_set]
    new_common = [(k, new_labels[i]) for i, k in enumerate(new_keys) if k in old_set]
    old_seq = [k for k, _ in old_common]
    new_seq = [k for k, _ in new_common]

    diffs = []
    moved = 0
    if old_seq != new_seq:
        moved = len(old_seq) - _lcs_len(old_seq, new_seq)
        for pos, (o, n) in enumerate(zip(old_common, new_common), 1):
            if o[0] != n[0]:
                diffs.append(f"position {pos}: old '{o[1]}' / new '{n[1]}'")
    return {"missing": missing, "added": added, "order_diffs": diffs, "moved": moved, "common": len(old_seq)}


def catalog_order_findings(engine: "DeepParityEngine", apps_old, apps_new, matched_pairs, old_base: str, new_base: str):
    """Checks that applications appear in the same order as on the Old portal (default 'All' view)."""
    ctx = {"old_url": old_base + "applications.html", "new_url": new_base + "applications.html"}
    if not matched_pairs:
        return
    old_pos = {a["direct_url"]: i for i, a in enumerate(apps_old)}
    new_pos = {a["direct_url"]: i for i, a in enumerate(apps_new)}
    pairs = sorted({(old_pos[o["direct_url"]], new_pos[n["direct_url"]], o["title"]) for o, n in matched_pairs})
    old_titles = [t for _, _, t in pairs]
    new_titles = [t for _, _, t in sorted(pairs, key=lambda p: p[1])]
    res = compare_order(old_titles, new_titles)
    if res["order_diffs"]:
        engine._add(ctx, "Applications Catalog Order", f"Application sorting differs from Old ({res['moved']} of {res['common']} out of place)",
                    "MEDIUM", "ORDER_MISMATCH", _short(old_titles, 10), _short(new_titles, 10),
                    f"Applications are not listed in the same order. {_short(res['order_diffs'], 8)}",
                    "Apply the same sorting rule/positions as the Old portal.", res["order_diffs"])
    engine.functional.append({
        "test_name": "Applications catalog ordering",
        "target_page": ctx["new_url"],
        "status": "FAIL" if res["order_diffs"] else "PASS",
        "evidence": (f"{res['moved']} of {res['common']} matched applications are in a different position." if res["order_diffs"]
                     else f"All {res['common']} matched applications appear in identical order.")
    })


class DeepParityEngine:
    def __init__(self):
        self.findings: List[Dict[str, Any]] = []
        self.functional: List[Dict[str, Any]] = []
        self.lang_reported: set = set()
        self.hover_done: set = set()
        self.pairs_compared = 0

    # ---------- page loading / extraction ----------
    async def load_page(self, page: Page, url: str) -> Tuple[Optional[int], Optional[str]]:
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            return None, str(e)
        try:
            await page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        await page.wait_for_timeout(1500)
        return (resp.status if resp else None), None

    async def extract_fingerprint(self, page: Page) -> Dict[str, Any]:
        merged: Dict[str, Any] = {k: [] for k in LIST_KEYS}
        merged["frames"] = []
        for frame in page.frames:
            is_main = frame == page.main_frame
            if not is_main and (not frame.url or frame.url == "about:blank"):
                continue
            try:
                data = await frame.evaluate(EXTRACT_JS)
            except Exception:
                continue
            source = "page" if is_main else frame.url
            if not is_main:
                merged["frames"].append(frame.url)
            for key in LIST_KEYS:
                for item in data.get(key, [])[:MAX_LIST]:
                    item["frame"] = source
                    merged[key].append(item)
        return merged

    # ---------- finding helper ----------
    def _add(self, ctx: Dict[str, Any], area: str, check: str, severity: str, status: str,
             old_value: str, new_value: str, explanation: str, fix: str, items: Optional[List[str]] = None):
        self.findings.append({
            "page_old": ctx["old_url"], "page_new": ctx["new_url"],
            "area": area, "check": check, "severity": severity, "status": status,
            "old_value": old_value, "new_value": new_value,
            "explanation": explanation, "recommendation": fix, "items": items or []
        })

    # ---------- comparisons ----------
    def compare_controls(self, old: List[Dict[str, Any]], new: List[Dict[str, Any]], ctx: Dict[str, Any]):
        by_label, by_icon = defaultdict(list), defaultdict(list)
        for c in new:
            if _n(c["label"]):
                by_label[_n(c["label"])].append(c)
            if _sem(c):
                by_icon[_sem(c)].append(c)
        used = set()

        def take(bucket):
            for c in bucket:
                if id(c) not in used:
                    used.add(id(c))
                    return c
            return None

        missing, hidden, disabled, renamed = Counter(), Counter(), Counter(), []
        for c in old:
            ln, sem = _n(c["label"]), _sem(c)
            if not ln and not sem:
                continue
            m = take(by_label.get(ln, [])) if ln else None
            if not m and sem:
                m = take(by_icon.get(sem, []))
            if not m and ln:
                pool = [x for x in new if id(x) not in used and _n(x["label"])]
                best = max(pool, key=lambda x: difflib.SequenceMatcher(None, ln, _n(x["label"])).ratio(), default=None)
                if best and difflib.SequenceMatcher(None, ln, _n(best["label"])).ratio() >= 0.8:
                    used.add(id(best))
                    renamed.append(f"'{c['label']}' -> '{best['label']}'")
                    continue
            desc = f"{c['kind']} '{c['label'] or c['icon']}' ({c['region']})"
            if not m:
                missing[desc] += 1
            elif c["visible"] and not m["visible"]:
                hidden[desc] += 1
            elif not c["disabled"] and m["disabled"]:
                disabled[desc] += 1

        for desc, n in missing.items():
            self._add(ctx, "Buttons & Controls", f"Control present in Old: {desc}", "HIGH", "MISSING",
                      f"Present{' x' + str(n) if n > 1 else ''}", "NOT FOUND",
                      f"{desc} exists on the Old page but is not present on the New page.",
                      "Add the missing control to the New page.")
        for desc in hidden:
            self._add(ctx, "Buttons & Controls", f"Control hidden: {desc}", "MEDIUM", "HIDDEN",
                      "Visible", "Present but not visible", f"{desc} is visible on Old but hidden on New.",
                      "Make the control visible.")
        for desc in disabled:
            self._add(ctx, "Buttons & Controls", f"Control disabled: {desc}", "MEDIUM", "DIFFERENT",
                      "Enabled", "Disabled", f"{desc} is enabled on Old but disabled on New.", "Enable the control.")
        if renamed:
            self._add(ctx, "Buttons & Controls", "Control labels changed", "LOW", "DIFFERENT",
                      _short([r.split(" -> ")[0] for r in renamed]), _short([r.split(" -> ")[1] for r in renamed]),
                      "Some controls exist on both portals with different wording.", "Confirm wording change is intended.",
                      renamed)
        added = [f"{c['kind']} '{c['label'] or c['icon']}'" for c in new if id(c) not in used and (_n(c["label"]) or _sem(c))]
        if added:
            self._add(ctx, "Buttons & Controls", "New controls added in New Portal", "INFO", "ADDED",
                      "-", _short(added), f"{len(added)} control(s) exist only on the New page (allowed enhancement).",
                      "No action.", added)

    def compare_fields(self, old: List[Dict[str, Any]], new: List[Dict[str, Any]], ctx: Dict[str, Any]):
        new_by = defaultdict(list)
        for f in new:
            new_by[(f["kind"], _n(f["label"]))].append(f)
        used = set()
        for f in old:
            key = (f["kind"], _n(f["label"]))
            cands = [x for x in new_by.get(key, []) if id(x) not in used]
            if not cands and not _n(f["label"]):
                cands = [x for x in new if x["kind"] == f["kind"] and not _n(x["label"]) and id(x) not in used]
            if not cands:
                self._add(ctx, "Form Fields", f"Field missing: {f['kind']} '{f['label']}'", "HIGH", "MISSING",
                          f"{f['kind']} '{f['label']}'", "NOT FOUND", "Input field exists on Old but not on New.",
                          "Add the missing field.")
                continue
            m = cands[0]
            used.add(id(m))
            if f["kind"] == "select" and f["options"]:
                res = compare_order(f["options"], m["options"])
                if res["missing"] or res["order_diffs"]:
                    self._add(ctx, "Dropdown Options", f"Dropdown '{f['label'] or 'unlabeled'}' options differ", "HIGH" if res["missing"] else "MEDIUM",
                              "MISSING" if res["missing"] else "ORDER_MISMATCH",
                              _short(f["options"]), _short(m["options"]),
                              (f"Missing options: {_short(res['missing'])}. " if res["missing"] else "") +
                              (f"Order differs: {_short(res['order_diffs'], 5)}" if res["order_diffs"] else ""),
                              "Restore options and ordering to match Old.")

    def compare_list_area(self, area: str, old: List[Dict[str, Any]], new: List[Dict[str, Any]], ctx: Dict[str, Any], severity: str = "HIGH"):
        res = compare_order([x["text"] for x in old], [x["text"] for x in new])
        if res["missing"]:
            self._add(ctx, area, f"{area}: {len(res['missing'])} item(s) missing", severity, "MISSING",
                      f"{len(old)} items", f"{len(new)} items", f"Missing in New: {_short(res['missing'])}",
                      "Restore the missing items.", res["missing"])
        if res["order_diffs"]:
            self._add(ctx, area, f"{area}: order differs from Old ({res['moved']} item(s) out of place)", "MEDIUM", "ORDER_MISMATCH",
                      _short([d.split(" / ")[0].replace("position ", "#") for d in res["order_diffs"]], 6),
                      _short([d.split(" / ")[1] for d in res["order_diffs"]], 6),
                      f"Sequence differs. {_short(res['order_diffs'], 6)}",
                      "Re-order items to match the Old portal.", res["order_diffs"])
        if res["added"]:
            self._add(ctx, area, f"{area}: {len(res['added'])} new item(s) in New", "INFO", "ADDED",
                      "-", _short(res["added"]), "Items present only on New (allowed enhancement).", "No action.", res["added"])

    def compare_tables(self, old: List[Dict[str, Any]], new: List[Dict[str, Any]], ctx: Dict[str, Any]) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
        pairs, used = [], set()
        for ot in old:
            oh = {_n(h["text"]) for h in ot["headers"] if _n(h["text"])}
            best, best_score = None, 0.0
            for nt in new:
                if id(nt) in used:
                    continue
                nh = {_n(h["text"]) for h in nt["headers"] if _n(h["text"])}
                score = len(oh & nh) / max(1, len(oh | nh)) if (oh or nh) else 0.0
                if score > best_score:
                    best, best_score = nt, score
            if best is None and len(old) == len(new):
                best = next((nt for nt in new if id(nt) not in used), None)
            if best is None:
                self._add(ctx, "Tables / Documentation", "Table missing in New", "HIGH", "MISSING",
                          f"Columns: {_short([h['text'] for h in ot['headers']])} ({ot['row_count']} rows)", "NOT FOUND",
                          "A data table exists on Old but no comparable table exists on New.", "Restore the table.")
                continue
            used.add(id(best))
            pairs.append((ot, best))
            self._compare_table_pair(ot, best, ctx)
        return pairs

    def _compare_table_pair(self, ot: Dict[str, Any], nt: Dict[str, Any], ctx: Dict[str, Any]):
        o_heads, n_heads = [h["text"] for h in ot["headers"]], [h["text"] for h in nt["headers"]]
        res = compare_order(o_heads, n_heads)
        if res["missing"]:
            self._add(ctx, "Table Columns", f"Column(s) missing: {_short(res['missing'])}", "HIGH", "COLUMN_MISSING",
                      _short(o_heads), _short(n_heads), f"Old has {len(o_heads)} columns, New has {len(n_heads)}. Missing: {_short(res['missing'])}",
                      "Add the missing column(s).", res["missing"])
        if res["order_diffs"]:
            self._add(ctx, "Table Columns", "Column order differs", "MEDIUM", "ORDER_MISMATCH",
                      _short(o_heads), _short(n_heads), _short(res["order_diffs"], 6), "Re-order columns to match Old.", res["order_diffs"])
        if res["added"]:
            self._add(ctx, "Table Columns", f"Extra column(s) in New: {_short(res['added'])}", "INFO", "ADDED",
                      _short(o_heads), _short(n_heads), "Additional columns only on New (allowed).", "No action.", res["added"])

        new_sort = {_n(h["text"]): h["sortable"] for h in nt["headers"]}
        lost = [h["text"] for h in ot["headers"] if h["sortable"] and _n(h["text"]) in new_sort and not new_sort[_n(h["text"])]]
        if lost:
            self._add(ctx, "Table Columns", f"Sortable column(s) no longer sortable: {_short(lost)}", "MEDIUM", "DIFFERENT",
                      "Sortable", "Not sortable", "Column header sorting present on Old is absent on New.", "Restore sorting.", lost)

        if ot["row_count"] != nt["row_count"]:
            self._add(ctx, "Table Data", f"Row count differs ({ot['row_count']} vs {nt['row_count']})",
                      "HIGH" if nt["row_count"] < ot["row_count"] else "INFO", "DIFFERENT" if nt["row_count"] < ot["row_count"] else "ADDED",
                      str(ot["row_count"]), str(nt["row_count"]), "Number of table rows differs.", "Verify all records were migrated.")
        o_first = [r[0] if r else "" for r in ot["rows"]]
        n_first = [r[0] if r else "" for r in nt["rows"]]
        rres = compare_order(o_first, n_first)
        if rres["missing"] and nt["row_count"] <= ot["row_count"]:
            self._add(ctx, "Table Data", f"{len(rres['missing'])} row(s) missing (by first column)", "HIGH", "MISSING",
                      _short(o_first), _short(n_first), f"Missing rows: {_short(rres['missing'])}", "Restore missing records.", rres["missing"])
        if rres["order_diffs"]:
            self._add(ctx, "Table Data", "Default row order differs from Old", "MEDIUM", "ORDER_MISMATCH",
                      _short(o_first, 6), _short(n_first, 6), _short(rres["order_diffs"], 6),
                      "Apply same default sorting as Old portal.", rres["order_diffs"])

    # ---------- public entry ----------
    async def compare_page_pair(self, page_old: Page, page_new: Page, old_url: str, new_url: str) -> Dict[str, Any]:
        ctx = {"old_url": old_url, "new_url": new_url}
        before = len(self.findings)
        s_old, e_old = await self.load_page(page_old, old_url)
        s_new, e_new = await self.load_page(page_new, new_url)
        if e_old or e_new or (s_old and s_old >= 400) or (s_new and s_new >= 400):
            self._add(ctx, "Page Load", "Page could not be compared", "HIGH", "BLOCKED",
                      f"HTTP {s_old}" if not e_old else e_old, f"HTTP {s_new}" if not e_new else e_new,
                      "One of the pages returned an error, so element-level parity could not be verified (NOT TESTED).",
                      "Fix page availability then re-run.")
            return {"tested": False, "findings": len(self.findings) - before}

        fo, fn = await self.extract_fingerprint(page_old), await self.extract_fingerprint(page_new)
        self.compare_controls(fo["controls"], fn["controls"], ctx)
        self.compare_fields(fo["fields"], fn["fields"], ctx)
        pairs = self.compare_tables(fo["tables"], fn["tables"], ctx)
        self.compare_list_area("Navigation Menu", fo["navigation"], fn["navigation"], ctx)
        self.compare_list_area("Content Links", fo["content_links"], fn["content_links"], ctx, severity="MEDIUM")
        self.compare_list_area("Headings", fo["headings"], fn["headings"], ctx, severity="MEDIUM")
        self.compare_list_area("Footer Links", fo["footer"], fn["footer"], ctx, severity="LOW")

        if pairs:
            await self.test_sorting(page_old, page_new, pairs, ctx)
        await self.test_refresh(page_old, page_new, fo, fn, ctx)
        await check_language(self, page_old, page_new, ctx)
        await check_hover(self, page_old, page_new, ctx, include_menus=self.pairs_compared < 2)
        self.pairs_compared += 1
        return {"tested": True, "findings": len(self.findings) - before, "iframes_old": fo["frames"], "iframes_new": fn["frames"]}

    # ---------- interactive checks ----------
    def _frame(self, page: Page, source: str):
        if source == "page":
            return page.main_frame
        return next((f for f in page.frames if f.url == source), None)

    async def _table_loc(self, page: Page, table: Dict[str, Any]):
        frame = self._frame(page, table.get("frame", "page"))
        if frame is None:
            return None
        return frame.locator("table, [role=table], [role=grid]").nth(table["index"])

    @staticmethod
    async def _read_col(loc, col: int) -> List[str]:
        return await loc.evaluate(
            r'''(t, c) => Array.from(t.querySelectorAll('tr,[role=row]'))
                .filter(r => r.querySelector('td,[role=cell],[role=gridcell]')).slice(0, 100)
                .map(r => { const cs = r.querySelectorAll('td,[role=cell],[role=gridcell]');
                            return ((cs[c] && (cs[c].innerText || cs[c].textContent)) || '').replace(/\s+/g, ' ').trim(); })''', col)

    @staticmethod
    async def _click_header(loc, idx: int):
        heads = loc.locator("thead th, thead td, [role=columnheader]")
        if await heads.count() <= idx:
            heads = loc.locator("tr").first.locator("th")
        await heads.nth(idx).click(timeout=4000)

    async def test_sorting(self, page_old: Page, page_new: Page, pairs, ctx: Dict[str, Any]):
        for ot, nt in pairs[:2]:
            new_idx = {_n(h["text"]): i for i, h in enumerate(nt["headers"]) if _n(h["text"])}
            tested = 0
            for oi, oh in enumerate(ot["headers"]):
                key = _n(oh["text"])
                if not oh["sortable"] or key not in new_idx or tested >= 5:
                    continue
                tested += 1
                ni = new_idx[key]
                name = f"Sort by column '{oh['text']}'"
                try:
                    results = {}
                    for direction in ("ascending click", "descending click"):
                        cols = {}
                        for label, page, tbl, idx in (("old", page_old, ot, oi), ("new", page_new, nt, ni)):
                            loc = await self._table_loc(page, tbl)
                            await self._click_header(loc, idx)
                            await page.wait_for_timeout(900)
                            loc = await self._table_loc(page, tbl)
                            cols[label] = await self._read_col(loc, idx)
                        results[direction] = cols
                    bad = []
                    for direction, cols in results.items():
                        n = min(len(cols["old"]), len(cols["new"]), 50)
                        if [_n(x) for x in cols["old"][:n]] != [_n(x) for x in cols["new"][:n]]:
                            bad.append(f"{direction}: old {_short(cols['old'][:5], 5)} / new {_short(cols['new'][:5], 5)}")
                    if bad:
                        self.functional.append({"test_name": name, "target_page": ctx["new_url"], "status": "FAIL",
                                                "evidence": "Sorted results differ between portals. " + " | ".join(bad)})
                        self._add(ctx, "Sorting", f"{name} gives different order", "HIGH", "DIFFERENT",
                                  "Old order", "New order", " | ".join(bad), "Align sort logic with Old.")
                    else:
                        self.functional.append({"test_name": name, "target_page": ctx["new_url"], "status": "PASS",
                                                "evidence": "Both portals returned the same column order after ascending and descending clicks."})
                except Exception as e:
                    self.functional.append({"test_name": name, "target_page": ctx["new_url"], "status": "NOT_TESTED",
                                            "evidence": f"Could not execute sort interaction: {str(e)[:160]}"})

    _REFRESH_SEL = ('[class*="refresh" i], [title*="refresh" i], [aria-label*="refresh" i], [title*="reload" i], '
                    'button:has(i[class*="sync" i]), button:has(i[class*="rotate" i]), button:has(i[class*="clockwise" i]), '
                    'button:has-text("Refresh"), a:has-text("Refresh")')

    async def _click_refresh(self, page: Page) -> Optional[str]:
        for frame in page.frames:
            try:
                loc = frame.locator(self._REFRESH_SEL).first
                if await loc.count() and await loc.is_visible():
                    await loc.click(timeout=4000)
                    await page.wait_for_timeout(1200)
                    return "clicked"
            except Exception as e:
                return f"error: {str(e)[:120]}"
        return None

    async def test_refresh(self, page_old: Page, page_new: Page, fo: Dict[str, Any], fn: Dict[str, Any], ctx: Dict[str, Any]):
        old_has = any(_sem(c) == "refresh" for c in fo["controls"])
        if not old_has:
            return
        res_old = await self._click_refresh(page_old)
        res_new = await self._click_refresh(page_new)
        name = "Refresh button"
        if res_new is None:
            status, ev = "FAIL", "Refresh button exists on Old portal but was not found on New portal."
        elif res_new.startswith("error"):
            status, ev = "FAIL", f"Refresh button found on New but click failed ({res_new})."
        elif res_old != "clicked":
            status, ev = "INCONCLUSIVE", f"Refresh executed on New; Old result: {res_old}."
        else:
            status, ev = "PASS", "Refresh button clicked on both portals without error."
        self.functional.append({"test_name": f"{name} ({ctx['new_url']})", "target_page": ctx["new_url"], "status": status, "evidence": ev})

    # ---------- catalog filters (applications page) ----------
    # Structure-based detection: finds the group of >=3 short clickable labels (button/a/li/label/tab...) that
    # sits outside nav/header/footer and outside the app cards. Works whatever markup the portal uses.
    _DETECT_FILTERS_JS = r'''() => {
      document.querySelectorAll('[data-qa-filter]').forEach(e => e.removeAttribute('data-qa-filter'));
      const norm = s => (s || '').replace(/\s+/g, ' ').trim();
      const vis = e => !!(e.getClientRects && e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
      const cardSel = '.ce_ctshoverbox, .isotope-item, .application, .app-card, [class*="hoverbox"]';
      const rank = {BUTTON: 0, A: 1, LABEL: 2, INPUT: 3, LI: 4, SPAN: 5, DIV: 6};
      const cands = Array.from(document.querySelectorAll(
        'button, a, li, label, [role=tab], [role=button], [data-filter], [data-category], [data-target], .btn, .nav-link, .badge, .chip, span[class*="filter"], div[class*="filter"]'))
        .filter(e => vis(e) && !e.closest('nav, header, footer, .navbar, .mod_navigation, #header, #footer, .modal, .offcanvas') &&
                     !e.closest(cardSel) && !e.querySelector('h1,h2,h3,h4,h5,h6') && !e.closest('[class*="breadcrumb"]'))
        .map(e => ({ e, text: norm(e.innerText || e.textContent || e.value || e.getAttribute('aria-label') || e.getAttribute('title')) }))
        .filter(c => c.text.length >= 1 && c.text.length <= 40 && !/^https?:/i.test(c.text));
      const set = new Set(cands.map(c => c.e));
      const groups = new Map();
      cands.forEach(c => {
        let p = c.e.parentElement, best = null;
        while (p && p !== document.body) {
          let n = 0;
          set.forEach(x => { if (p.contains(x)) n++; });
          if (n >= 3) { best = p; break; }
          p = p.parentElement;
        }
        if (best) { if (!groups.has(best)) groups.set(best, []); groups.get(best).push(c); }
      });
      let winner = null, top = -1;
      groups.forEach((items, anc) => {
        const texts = new Set(items.map(i => i.text.toLowerCase()));
        if (texts.size < 3 || texts.size > 25) return;
        let score = 0;
        if (Array.from(texts).some(t => /^(all|alle|tout|todos|tous|tutti|all apps)\b/.test(t))) score += 10;
        if (items.some(i => i.e.hasAttribute('data-filter') || i.e.hasAttribute('data-category') || /filter/i.test(anc.className + ' ' + i.e.className))) score += 6;
        if (items.every(i => ['BUTTON', 'A', 'LABEL', 'LI', 'INPUT'].includes(i.e.tagName))) score += 2;
        score -= Math.min(items.length, 25) * 0.05;
        if (score > top) { top = score; winner = items; }
      });
      if (!winner || top < 2) return { labels: [], candidates: cands.slice(0, 15).map(c => c.text) };
      const byText = new Map();
      winner.forEach(c => {
        const k = c.text.toLowerCase();
        if (!byText.has(k) || (rank[c.e.tagName] ?? 9) < (rank[byText.get(k).e.tagName] ?? 9)) byText.set(k, c);
      });
      const labels = [];
      Array.from(byText.values()).forEach((c, i) => { c.e.setAttribute('data-qa-filter', String(i)); labels.push(c.text); });
      return { labels, candidates: [] };
    }'''

    async def _detect_filters(self, page: Page) -> Dict[str, Any]:
        for frame in [page.main_frame]:
            try:
                return await frame.evaluate(self._DETECT_FILTERS_JS)
            except Exception as e:
                return {"labels": [], "candidates": [], "error": str(e)[:120]}
        return {"labels": [], "candidates": []}

    async def compare_catalog_filters(self, page_old: Page, page_new: Page, ctx: Dict[str, Any],
                                      scrape_old, scrape_new, canon_old: Dict[str, str], canon_new: Dict[str, str]):
        """Clicks identical filter buttons on both portals and compares the visible applications and their order."""
        await self.load_page(page_old, ctx["old_url"])
        await self.load_page(page_new, ctx["new_url"])
        fo, fn = await self._detect_filters(page_old), await self._detect_filters(page_new)
        lo, ln = fo["labels"], fn["labels"]
        if not lo or not ln:
            self.functional.append({
                "test_name": "Catalog category filters", "target_page": ctx["new_url"], "status": "NOT_TESTED",
                "evidence": (f"Filter group detected on Old: {_short(lo) or 'none'}; on New: {_short(ln) or 'none'}. "
                             f"Clickable labels seen (Old): {_short(fo.get('candidates', []), 8)}; (New): {_short(fn.get('candidates', []), 8)}. "
                             "Not marked PASS or FAIL because the filter group could not be identified on one portal.")
            })
            return
        res = compare_order(lo, ln)
        if res["missing"]:
            self._add(ctx, "Catalog Filters", f"Filter(s) missing in New: {_short(res['missing'])}", "HIGH", "MISSING",
                      _short(lo), _short(ln), f"Old filters: {_short(lo)}. New filters: {_short(ln)}.",
                      "Add the missing category filter(s).", res["missing"])
        if res["order_diffs"]:
            self._add(ctx, "Catalog Filters", "Filter order differs from Old", "MEDIUM", "ORDER_MISMATCH",
                      _short(lo), _short(ln), _short(res["order_diffs"], 6), "Re-order filters to match Old.", res["order_diffs"])

        new_idx = {_n(t): i for i, t in enumerate(ln)}
        for oi, label in enumerate(lo):
            key = _n(label)
            if key not in new_idx:
                continue
            name = f"Catalog filter '{label}'"
            try:
                await page_old.locator(f'[data-qa-filter="{oi}"]').first.click(timeout=4000)
                await page_new.locator(f'[data-qa-filter="{new_idx[key]}"]').first.click(timeout=4000)
                await page_old.wait_for_timeout(1200)
                await page_new.wait_for_timeout(1200)
                vo = [a for a in await scrape_old(page_old) if a.get("visible")]
                vn = [a for a in await scrape_new(page_new) if a.get("visible")]
                ko = [canon_old.get(a["direct_url"], a["title"]) for a in vo]
                kn = [canon_new.get(a["direct_url"], a["title"]) for a in vn]
                res = compare_order(ko, kn)
                if res["missing"] or res["order_diffs"]:
                    self.functional.append({"test_name": name, "target_page": ctx["new_url"], "status": "FAIL",
                                            "evidence": f"Old shows {len(vo)} apps, New shows {len(vn)}. Missing in New: {_short(res['missing'])}. Order: {_short(res['order_diffs'], 5)}"})
                    self._add(ctx, "Catalog Filters", f"Filter '{label}' result differs from Old", "HIGH", "DIFFERENT",
                              f"{len(vo)} apps: {_short(ko, 8)}", f"{len(vn)} apps: {_short(kn, 8)}",
                              f"Missing in New: {_short(res['missing'])}. Order: {_short(res['order_diffs'], 5)}",
                              "Align category assignment and ordering with Old.", res["missing"] + res["order_diffs"])
                else:
                    self.functional.append({"test_name": name, "target_page": ctx["new_url"], "status": "PASS",
                                            "evidence": f"Both portals show the same {len(vo)} application(s) in the same order."})
            except Exception as e:
                self.functional.append({"test_name": name, "target_page": ctx["new_url"], "status": "NOT_TESTED",
                                        "evidence": f"Could not execute filter interaction: {str(e)[:160]}"})

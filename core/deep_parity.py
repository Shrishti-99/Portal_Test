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
import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from playwright.async_api import Page

from core.foreground import announce, banner_visible
from core.stability import wait_for_stable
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
  // where an element sits (survives a page reload) + a short text fingerprint to verify it is still the same element
  const cssPath = e => { const parts = []; let n = e;
    while (n && n.nodeType === 1 && n !== document.documentElement) { let i = 1, sib = n; while ((sib = sib.previousElementSibling)) i++; parts.unshift(n.tagName.toLowerCase() + ':nth-child(' + i + ')'); n = n.parentElement; }
    return 'html > ' + parts.join(' > '); };
  const txtKey = e => ((e.innerText || e.textContent || e.value || '') + '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '').slice(0, 30);
  const where = e => ({ p: cssPath(e), t: txtKey(e) });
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
    const href = tag === 'a' ? (e.href || '') : '';
    controls.push({
      ...where(e),
      kind: tag === 'a' ? 'link-button' : (e.getAttribute('role') || tag),
      href,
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
      ...where(e),
      kind: tag === 'input' ? (e.type || 'text') : tag,
      label: norm(lab).slice(0, 120),
      placeholder: norm(e.getAttribute('placeholder') || '').slice(0, 120),
      name: (e.getAttribute('name') || e.id || '').slice(0, 60),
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
      ...where(h),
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

  const cardSel = '.ce_ctshoverbox, .isotope-item, .application, .app-card, [class*="hoverbox"]';
  const isCard = e => !!(e.closest(cardSel) || e.closest('a'));
  const dedupe = arr => { const s = new Set(); return arr.filter(x => { const k = x.text + '|' + (x.href || ''); if (s.has(k)) return false; s.add(k); return true; }); };
  const linkText = a => norm(a.innerText || a.textContent) || a.getAttribute('aria-label') || a.getAttribute('title') || '';
  const navigation = dedupe(Array.from(document.querySelectorAll('nav a, .mod_navigation a, .navbar a, header a, .dropdown-menu a'))
    .map(a => ({ ...where(a), text: linkText(a), href: a.href || '', visible: visible(a) })).filter(x => x.text));
  const footer = dedupe(Array.from(document.querySelectorAll('footer a, #footer a'))
    .map(a => ({ ...where(a), text: linkText(a), href: a.href || '', visible: visible(a) })).filter(x => x.text));
  const mainEl = document.querySelector('main, #main, .main, [role=main]') || document.body;
  const content_links = dedupe(Array.from(mainEl.querySelectorAll('a[href]'))
    .filter(a => !a.closest('nav,header,footer,.navbar,.mod_navigation,#header,#footer'))
    .map(a => ({ ...where(a), text: linkText(a), href: a.href || '', visible: visible(a), card: !!(a.closest(cardSel) || a.querySelector('h1,h2,h3,h4,h5,h6')) })).filter(x => x.text));
  const headings = Array.from(mainEl.querySelectorAll('h1,h2,h3,h4')).map(h => ({ ...where(h), text: norm(h.innerText || h.textContent), visible: visible(h), card: isCard(h) })).filter(x => x.text);

  const text = norm((document.body && document.body.innerText) || '').slice(0, 200000);
  return { controls, fields, tables, navigation, footer, content_links, headings, text };
}'''

# Components whose horizontal position (left / centre / right) is compared between the portals.
# Found structurally (a run of numbered links = pagination; a few icon-only buttons = view switcher ...), not by class name.
LAYOUT_JS = r"""() => {
  document.querySelectorAll('[data-qa-lay]').forEach(e => e.removeAttribute('data-qa-lay'));
  if (window !== window.top) return [];
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const sy = window.scrollY;
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return r.width > 4 && r.height > 4 && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0'; };
  const inChrome = e => !!e.closest('.dropdown-menu,.offcanvas,.modal,[role=menu],[role=dialog]');
  const span = els => { let l = 1e9, r = -1e9, t = 1e9, b = -1e9;
    els.forEach(e => { const q = e.getBoundingClientRect(); l = Math.min(l, q.left); r = Math.max(r, q.right); t = Math.min(t, q.top); b = Math.max(b, q.bottom); });
    return { l, r, t, b }; };
  const bucket = (l, r) => { const c = ((l + r) / 2) / vw; return c < 0.38 ? 'left' : (c > 0.62 ? 'right' : 'center'); };
  const out = [], seenKind = new Set();
  const add = (kind, label, els, root) => {
    if (seenKind.has(kind) || !els.length) return;
    const sp = span(els);
    if (sp.r - sp.l > vw * 0.7) return;            // spans (almost) the full width: alignment means nothing
    seenKind.add(kind);
    (root || els[0]).setAttribute('data-qa-lay', kind);
    out.push({ kind, label, align: bucket(sp.l, sp.r), x: Math.round(sp.l), top: Math.round(sp.t + sy), w: Math.round(sp.r - sp.l), count: els.length });
  };

  // pagination: a container whose visible children are mostly short numeric / arrow items, at least two real numbers
  const pageTok = /^(\d{1,3}|\u00ab|\u00bb|\u2039|\u203a|<|>|<<|>>|\.\.\.|\u2026|prev(ious)?|next|first|last|prethodna|sljede\u0107a|zadnja|prva)$/i;
  const pagCands = Array.from(document.querySelectorAll('ul,ol,nav,div,p,span')).filter(c => {
    if (!vis(c) || inChrome(c)) return false;
    const kids = Array.from(c.children).filter(vis);
    if (kids.length < 3 || kids.length > 16) return false;
    const texts = kids.map(k => norm(k.innerText || k.textContent || k.getAttribute('aria-label') || ''));
    const nums = texts.filter(t => /^\d{1,3}$/.test(t)).length;
    return nums >= 2 && texts.every(t => pageTok.test(t) || t.length <= 3) && kids.some(k => k.matches('a,button,li') || k.querySelector('a,button'));
  });
  if (pagCands.length) add('pagination', 'Pagination (page numbers)', Array.from(pagCands[0].children).filter(vis), pagCands[0]);

  // view switcher: 2-4 sibling icon-only buttons/links (grid / list / table toggles)
  const iconOnly = e => !norm(e.innerText || e.textContent) && (e.querySelector('i,svg,img') || /icon|fa-|bi-/.test(e.className || ''));
  for (const c of document.querySelectorAll('div,ul,span,nav,p')) {
    if (!vis(c) || inChrome(c) || c.closest('header,#header,.header,footer,#footer,nav.navbar')) continue;
    const kids = Array.from(c.children).filter(vis);
    if (kids.length >= 2 && kids.length <= 4 && kids.every(k => k.matches('a,button,label') && iconOnly(k))) { add('view-switcher', 'View switcher (grid / list buttons)', kids, c); break; }
  }

  // search / filter box in the content area
  const box = Array.from(document.querySelectorAll('input[type=search],input[placeholder],input[name*=search i],input[name*=filter i],input[id*=filter i],input[id*=search i]'))
    .filter(e => vis(e) && !e.closest('header,#header,.header,footer,#footer,nav,.modal,.offcanvas') && e.type !== 'hidden' && e.type !== 'password')[0];
  if (box) add('search-box', 'Search / filter box', [box.closest('.input-group') || box], box.closest('.input-group') || box);

  // breadcrumb
  const bc = document.querySelector('nav[aria-label*=bread i],.breadcrumb,.mod_breadcrumb,[class*=breadcrumb]');
  if (bc && vis(bc)) { const items = Array.from(bc.querySelectorAll('a,li,span')).filter(vis); if (items.length) add('breadcrumb', 'Breadcrumb', items.slice(0, 12), bc); }

  // page title: measure the text itself (the h1 element usually spans the full width)
  const h1 = Array.from(document.querySelectorAll('main h1,#main h1,.main h1,h1')).filter(e => vis(e) && !e.closest('header,#header,.header,nav,footer'))[0];
  if (h1) { const rg = document.createRange(); rg.selectNodeContents(h1); const q = rg.getBoundingClientRect();
    if (q.width > 4) { seenKind.add('page-title'); h1.setAttribute('data-qa-lay', 'page-title');
      out.push({ kind: 'page-title', label: 'Page title (H1)', align: bucket(q.left, q.right), x: Math.round(q.left), top: Math.round(q.top + sy), w: Math.round(q.width), count: 1 }); } }
  return out;
}"""

LAYOUT_NAMES = {
    "pagination": "Pagination (page numbers)", "view-switcher": "View switcher (grid / list buttons)", "search-box": "Search / filter box",
    "breadcrumb": "Breadcrumb", "page-title": "Page title (H1)",
}

LIST_KEYS = ("controls", "fields", "tables", "navigation", "footer", "content_links", "headings")


def _n(text: str, mask_digits: bool = False) -> str:
    """Comparison key: case-, accent-, punctuation- and whitespace-insensitive (optionally digit-insensitive)."""
    folded = unicodedata.normalize("NFKD", text or "")
    folded = "".join(c for c in folded if not unicodedata.combining(c)).lower()
    if mask_digits:
        folded = re.sub(r"\d+", "0", folded)
    return re.sub(r"[\W_]+", "", folded)


# Brand renames that are not regressions (Twitter became X).
_LABEL_ALIASES = {"twitter": "x"}
_LOGOUT_LABEL = re.compile(r"log-?out|sign-?out|logoff")
_LOGOUT_HREF = re.compile(r"log-?out|sign-?out|odjav", re.IGNORECASE)
_HOST_ALIASES = {"twitter.com": "x.com"}


def _label_key(text: str) -> str:
    key = _n(text)
    return _LABEL_ALIASES.get(key, key)


def href_key(href: str, base: str = "") -> str:
    """Where a link goes, independent of host, market prefix, file extension, query and label wording.
    Lets 'Logout' (old) match 'Odjava' (new) and 'Twitter' match 'X'."""
    href = (href or "").strip()
    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
        return ""
    parsed = urlparse(href)
    if parsed.scheme not in ("http", "https") or parsed.fragment:
        return ""  # '#skip' style anchors resolve to the current page and would match any link to that page
    clean = parsed._replace(query="", fragment="").geturl()
    if base and clean.lower().startswith(base.rstrip("/").lower()):
        path = clean[len(base.rstrip("/")):]
        prefix = "portal:"
    else:
        host = (parsed.hostname or "").lower().removeprefix("www.")
        prefix = _HOST_ALIASES.get(host, host) + ":"
        path = parsed.path
    path = re.sub(r"\.(html?|php)$", "", path.rstrip("/").lower())
    if not path:
        return ""  # the site root is what many unrelated links (logo, HOME, breadcrumb) point to
    return prefix + path


def align_by_href(old_items: List[Dict[str, Any]], new_items: List[Dict[str, Any]], old_base: str = "", new_base: str = ""):
    """Items whose label differs but whose link target is the same are the same item reworded/translated.
    Returns (new_items_with_old_wording, [(old_text, new_text)])."""
    new_texts = {_label_key(x["text"]) for x in new_items}
    old_texts = {_label_key(x["text"]) for x in old_items}
    by_href: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for x in new_items:
        k = href_key(x.get("href", ""), new_base)
        if k:
            by_href[k].append(x)
    renames, aligned, taken = [], [], set()
    rename_for: Dict[int, str] = {}
    for o in old_items:
        if _label_key(o["text"]) in new_texts:
            continue
        k = href_key(o.get("href", ""), old_base)
        cand = next((x for x in by_href.get(k, []) if id(x) not in taken and _label_key(x["text"]) not in old_texts), None) if k else None
        if cand:
            taken.add(id(cand))
            rename_for[id(cand)] = o["text"]
            renames.append((o["text"], cand["text"]))
    for x in new_items:
        aligned.append({**x, "text": rename_for[id(x)]} if id(x) in rename_for else x)
    return aligned, renames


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


def compare_order(old_labels: List[str], new_labels: List[str], mask_digits: bool = False) -> Dict[str, Any]:
    """Compares missing items, additions and relative ordering of the items common to both lists."""
    def key(x: str) -> str:
        k = _n(x, mask_digits)
        return _LABEL_ALIASES.get(k, k)

    old_keys = _with_occurrence([key(x) for x in old_labels])
    new_keys = _with_occurrence([key(x) for x in new_labels])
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


def _fkey(finding: Dict[str, Any]) -> str:
    return f"{finding['area']}|{finding['check']}|{finding['status']}"


class DeepParityEngine:
    def __init__(self, confirm: bool = True, evidence_dir: Optional[Path] = None,
                 expected_languages: Optional[List[str]] = None, log: Optional[Callable[[str], None]] = None):
        self.findings: List[Dict[str, Any]] = []
        self.functional: List[Dict[str, Any]] = []
        self.suppressed: List[Dict[str, Any]] = []   # findings that did not reproduce on the confirmation re-run
        self.lang_reported: set = set()
        self.hover_done: set = set()
        self.pairs_compared = 0
        self.confirm = confirm
        self.evidence_dir = evidence_dir
        self.expected_languages = expected_languages or []
        self.known_names: set = set()    # product/application names: proper nouns are never "wrong-language" text
        self._log = log or (lambda m: None)
        self._sink: Optional[List[Dict[str, Any]]] = None
        self.old_base = ""
        self.new_base = ""
        self.align_sort = False
        self.menus_done: set = set()          # trigger labels already compared on an earlier page (site-wide menus)
        self._menu_evidence: List[Dict[str, Any]] = []
        self._hl: Dict[str, List[Dict[str, str]]] = {"old": [], "new": []}
        self._blob: Dict[str, str] = {"old": "", "new": ""}
        self.page_evidence: List[Dict[str, Any]] = []

    # ---------- page loading / extraction ----------
    async def load_page(self, page: Page, url: str) -> Tuple[Optional[int], Optional[str]]:
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            return None, str(e)
        await wait_for_stable(page, 9000)
        if urlparse(page.url).hostname != urlparse(url).hostname:
            return None, f"Redirected to {urlparse(page.url).hostname} (session lost or access denied)"
        return (resp.status if resp else None), None

    async def _load_pair(self, page_old: Page, page_new: Page, old_url: str, new_url: str):
        return await self.load_page(page_old, old_url), await self.load_page(page_new, new_url)

    async def _step(self, page_old: Page, page_new: Page, text: str):
        await announce(page_old, text)
        await announce(page_new, text)

    async def extract_fingerprint(self, page: Page) -> Dict[str, Any]:
        merged: Dict[str, Any] = {k: [] for k in LIST_KEYS}
        merged["frames"] = []
        merged["text"] = ""
        merged["layout"] = []
        for frame in page.frames:
            is_main = frame == page.main_frame
            if not is_main and (not frame.url or frame.url == "about:blank"):
                continue
            try:
                data = await frame.evaluate(EXTRACT_JS)
            except Exception:
                continue
            source = "page" if is_main else frame.url
            merged["text"] += " " + (data.get("text") or "")
            if not is_main:
                merged["frames"].append(frame.url)
            for key in LIST_KEYS:
                for item in data.get(key, [])[:MAX_LIST]:
                    item["frame"] = source
                    merged[key].append(item)
        try:
            merged["layout"] = await page.main_frame.evaluate(LAYOUT_JS)
        except Exception:
            merged["layout"] = []
        return merged

    # ---------- finding helper ----------
    def _add(self, ctx: Dict[str, Any], area: str, check: str, severity: str, status: str,
             old_value: str, new_value: str, explanation: str, fix: str, items: Optional[List[str]] = None,
             marks: Optional[List[Dict[str, str]]] = None):
        """`marks` = on-page elements this finding is about: [{"side": "old"|"new", "label": text, "note": why, "sel": css?}].
        They are outlined and numbered in the screenshots and let the dashboard open exactly this finding's picture."""
        refs = []
        for m in marks or []:
            k = self._register_mark(m["side"], m.get("label", ""), m.get("note", ""), m.get("sel", ""),
                                    m.get("p", ""), m.get("frame", "page"), m.get("t", ""))
            if k and {"side": m["side"], "k": k} not in refs:
                refs.append({"side": m["side"], "k": k})
        (self._sink if self._sink is not None else self.findings).append({
            "page_old": ctx["old_url"], "page_new": ctx["new_url"],
            "area": area, "check": check, "severity": severity, "status": status,
            "old_value": old_value, "new_value": new_value,
            "explanation": explanation, "recommendation": fix, "items": items or [], "marks": refs
        })

    # ---------- comparisons ----------
    def _present(self, side: str, label: str) -> bool:
        """True when the label's text is visible somewhere on that portal's page, whatever element renders it.
        Guards against markup differences (links in an iframe vs cells in a table) being reported as missing content."""
        key = _n(label)
        return len(key) >= 3 and key in self._blob[side]

    def _register_mark(self, side: str, label: str, note: str, sel: str = "", path: str = "", frame: str = "page", txt: str = "") -> str:
        """Identity of a marked element: its position in the page (`path`, verified by `txt`) when known; otherwise a css
        selector, otherwise its visible text. Position-based marks work for unlabeled dropdowns, icon buttons, radios..."""
        if path:
            key = "e:" + hashlib.md5(f"{frame}|{path}".encode()).hexdigest()[:10]
        elif sel:
            key = f"sel:{sel}"
        else:
            key = _n(label)
        if not key:
            return ""
        if not any(h["k"] == key for h in self._hl[side]) and len(self._hl[side]) < 60:
            self._hl[side].append({"k": key, "label": label or "(element without text)", "note": note, "sel": sel, "path": path, "frame": frame, "txt": txt})
        return key

    @staticmethod
    def _label_marks(side: str, labels: List[str], note: str) -> List[Dict[str, str]]:
        return [{"side": side, "label": l, "note": note} for l in labels if l]

    @staticmethod
    def _el_marks(side: str, elements: List[Dict[str, Any]], note: str, limit: int = 12, name: str = "") -> List[Dict[str, str]]:
        """Marks for concrete extracted elements (they carry their page position). Falls back to the element's text."""
        out = []
        for e in elements[:limit]:
            label = name or e.get("label") or e.get("text") or e.get("placeholder") or ""
            if not label:
                label = {"select": "dropdown (no visible label)", "radio": "radio button", "checkbox": "checkbox"}.get(e.get("kind", ""), e.get("kind", "") or "element")
            out.append({"side": side, "label": label, "note": note, "p": e.get("p", ""), "t": e.get("t", ""), "frame": e.get("frame", "page")})
        return out

    def compare_controls(self, old: List[Dict[str, Any]], new: List[Dict[str, Any]], ctx: Dict[str, Any],
                         new_links: Optional[List[Dict[str, Any]]] = None):
        """Matches by label, then link target, then icon, then fuzzy wording. A control that is not styled as a button
        on the New page (plain nav link) is still found through `new_links`, so markup changes are not reported as missing."""
        by_label, by_icon, by_href = defaultdict(list), defaultdict(list), defaultdict(list)
        for c in new:
            if _label_key(c["label"]):
                by_label[_label_key(c["label"])].append(c)
            if _sem(c):
                by_icon[_sem(c)].append(c)
            hk = href_key(c.get("href", ""), self.new_base)
            if hk:
                by_href[hk].append(c)
        link_labels = {_label_key(x["text"]) for x in (new_links or [])}
        link_hrefs = {href_key(x.get("href", ""), self.new_base) for x in (new_links or [])} - {""}
        used = set()

        def take(bucket):
            free = [c for c in bucket if id(c) not in used]
            pick = next((c for c in free if c["visible"]), free[0] if free else None)  # prefer the visible counterpart
            if pick is not None:
                used.add(id(pick))
            return pick

        logout_links = [x for x in list(new) + list(new_links or []) if _LOGOUT_HREF.search(x.get("href", "") or "")]

        missing: Dict[Tuple[str, str], set] = defaultdict(set)
        missing_unseen: Dict[Tuple[str, str], set] = defaultdict(set)
        hidden: Dict[Tuple[str, str], set] = defaultdict(set)
        disabled: Dict[Tuple[str, str], set] = defaultdict(set)
        els: Dict[Tuple[str, Tuple[str, str]], List[Dict[str, Any]]] = defaultdict(list)   # the concrete elements behind each finding
        renamed: List[str] = []
        renamed_els: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]] = []
        for c in old:
            ln, sem, hk = _label_key(c["label"]), _sem(c), href_key(c.get("href", ""), self.old_base)
            if not ln and not sem:
                continue
            m = take(by_label.get(ln, [])) if ln else None
            if not m and hk:
                m = take(by_href.get(hk, []))
                if m and _label_key(m["label"]) != ln:
                    renamed.append(f"'{c['label']}' -> '{m['label']}'")
                    renamed_els.append((c, m))
            if not m and sem:
                m = take(by_icon.get(sem, []))
            if not m and ln:
                pool = [x for x in new if id(x) not in used and _label_key(x["label"])]
                best = max(pool, key=lambda x: difflib.SequenceMatcher(None, ln, _label_key(x["label"])).ratio(), default=None)
                if best and difflib.SequenceMatcher(None, ln, _label_key(best["label"])).ratio() >= 0.8:
                    used.add(id(best))
                    renamed.append(f"'{c['label']}' -> '{best['label']}'")
                    renamed_els.append((c, best))
                    continue
            if not m and _LOGOUT_LABEL.fullmatch(ln or "") and logout_links:
                continue  # 'Logout' button vs a translated logout link: same function, found by its target
            if not m and ((ln and ln in link_labels) or (hk and hk in link_hrefs)):
                continue  # exists on the New page as a plain link
            if not m and ln and self._present("new", c["label"]):
                continue  # the text is on the New page, just not rendered as a control
            if m and c["visible"] and not m["visible"] and hk:
                # the same-label counterpart is hidden (e.g. a collapsed dropdown); look for a visible link to the same target
                alt = next((x for x in list(by_href.get(hk, [])) + list(new_links or [])
                            if x.get("visible") and href_key(x.get("href", ""), self.new_base) == hk and id(x) not in used), None)
                if alt:
                    used.add(id(alt))
                    continue  # a visible link to the same target exists: not hidden, at most reworded
            ident = (c["kind"], c["label"] or c["icon"])
            if not m and not c["visible"]:
                missing_unseen[ident].add(c["region"])  # not on screen in Old either (collapsed menu, hidden widget)
            elif not m:
                missing[ident].add(c["region"]); els["missing", ident].append(c)
            elif c["visible"] and not m["visible"]:
                hidden[ident].add(c["region"]); els["hidden", ident].append(c)
            elif not c["disabled"] and m["disabled"]:
                disabled[ident].add(c["region"]); els["disabled", ident].append(c)

        def describe(ident, regions):
            return f"{ident[0]} '{ident[1]}' ({', '.join(sorted(regions))})"

        for ident, regions in missing.items():
            desc = describe(ident, regions)
            self._add(ctx, "Buttons & Controls", f"Control present in Old: {desc}", "HIGH", "MISSING",
                      "Present", "NOT FOUND",
                      f"{desc} exists on the Old page but is not present on the New page (checked by label, link target and icon).",
                      "Add the missing control to the New page.", marks=self._el_marks("old", els["missing", ident], "Missing on New portal", name=ident[1]))
        if missing_unseen:
            names = [f"{k[0]} '{k[1]}'" for k in missing_unseen]
            self._add(ctx, "Buttons & Controls", f"Hidden element(s) of Old not found on New: {_short(names, 4)}", "LOW", "HIDDEN_MISSING",
                      "In the page markup, not visible on screen", "NOT FOUND",
                      f"{len(names)} element(s) exist in the Old page's markup but are not visible to a user (collapsed menu or hidden widget) and are not on the New page. "
                      "Open the menu/widget on both portals to confirm whether users can reach them.",
                      "Check the collapsed menus / hidden widgets manually.", names)
        for ident, regions in hidden.items():
            desc = describe(ident, regions)
            self._add(ctx, "Buttons & Controls", f"Control hidden: {desc}", "MEDIUM", "HIDDEN",
                      "Visible", "Present but not visible", f"{desc} is visible on Old but hidden on New.",
                      "Make the control visible.", marks=self._el_marks("old", els["hidden", ident], "Visible on Old, hidden on New", name=ident[1]))
        for ident, regions in disabled.items():
            desc = describe(ident, regions)
            self._add(ctx, "Buttons & Controls", f"Control disabled: {desc}", "MEDIUM", "DIFFERENT",
                      "Enabled", "Disabled", f"{desc} is enabled on Old but disabled on New.", "Enable the control.",
                      marks=self._el_marks("old", els["disabled", ident], "Enabled on Old, disabled on New", name=ident[1]))
        if renamed:
            self._add(ctx, "Buttons & Controls", "Control labels changed", "LOW", "RENAMED",
                      _short([r.split(" -> ")[0] for r in renamed]), _short([r.split(" -> ")[1] for r in renamed]),
                      "Some controls exist on both portals (same target/icon) with different wording, e.g. translated or rebranded.",
                      "Confirm wording change is intended.", renamed,
                      marks=self._el_marks("old", [o for o, _ in renamed_els], "Wording differs on New portal", limit=6)
                            + self._el_marks("new", [n for _, n in renamed_els if n], "Wording differs from Old portal", limit=6))
        added = [f"{c['kind']} '{c['label'] or c['icon']}'" for c in new if id(c) not in used and (_n(c["label"]) or _sem(c))]
        if added:
            self._add(ctx, "Buttons & Controls", "New controls added in New Portal", "INFO", "ADDED",
                      "-", _short(added), f"{len(added)} control(s) exist only on the New page (allowed enhancement).",
                      "No action.", added,
                      marks=self._el_marks("new", [c for c in new if id(c) not in used and (_n(c["label"]) or _sem(c))], "Only on New portal", limit=20))

    def compare_layout(self, old: List[Dict[str, Any]], new: List[Dict[str, Any]], ctx: Dict[str, Any]):
        """Same component, different horizontal position (e.g. pagination right-aligned on Old, left-aligned on New)."""
        new_by = {x["kind"]: x for x in new}
        for o in old:
            n = new_by.get(o["kind"])
            name = LAYOUT_NAMES.get(o["kind"], o["label"])
            sel = f'[data-qa-lay="{o["kind"]}"]'
            if n is None:
                if o["kind"] in ("pagination", "search-box", "view-switcher"):
                    self._add(ctx, "Layout / Position", f"{name} present on Old but not found on New", "MEDIUM", "MISSING",
                              f"{name} ({o['align']})", "NOT FOUND",
                              f"{name} is shown on the Old page but no equivalent component was found on the New page. "
                              "If the New page simply has less data this can be fine; otherwise it is a missing control.",
                              "Check whether the component is expected on this page.",
                              marks=[{"side": "old", "label": name, "note": "Not found on New portal", "sel": sel}])
                continue
            if o["align"] != n["align"]:
                self._add(ctx, "Layout / Position", f"{name}: {o['align']}-aligned on Old, {n['align']}-aligned on New", "LOW", "LAYOUT",
                          f"{o['align']} (starts {o['x']}px from the left edge)", f"{n['align']} (starts {n['x']}px from the left edge)",
                          f"The {name.lower()} sits on the {o['align']} on the Old portal but on the {n['align']} on the New portal.",
                          "Align the component the same way as the Old portal, or mark the difference as expected.",
                          marks=[{"side": "old", "label": name, "note": f"{o['align']}-aligned on Old", "sel": sel},
                                 {"side": "new", "label": name, "note": f"{n['align']}-aligned on New", "sel": sel}])

    def compare_fields(self, old: List[Dict[str, Any]], new: List[Dict[str, Any]], ctx: Dict[str, Any]):
        new_by = defaultdict(list)
        for f in new:
            for text in {_n(f["label"]), _n(f.get("placeholder", ""))} - {""}:
                new_by[(f["kind"], text)].append(f)
            if not _n(f["label"]) and not _n(f.get("placeholder", "")):
                new_by[(f["kind"], "")].append(f)
        used = set()
        for f in old:
            key = (f["kind"], _n(f["label"]))
            cands = [x for x in new_by.get(key, []) if id(x) not in used]
            if not cands and _n(f.get("placeholder", "")):
                cands = [x for x in new_by.get((f["kind"], _n(f["placeholder"])), []) if id(x) not in used]
            if not cands and not _n(f["label"]):
                cands = [x for x in new if x["kind"] == f["kind"] and not _n(x["label"]) and id(x) not in used]
            if not cands and f["kind"] == "select" and f["options"]:
                old_opts = {_n(o) for o in f["options"]} - {""}
                best, best_score = None, 0.0
                for x in new:
                    if x["kind"] != "select" or id(x) in used or not x["options"]:
                        continue
                    new_opts = {_n(o) for o in x["options"]} - {""}
                    score = len(old_opts & new_opts) / max(1, len(old_opts | new_opts))
                    if score > best_score:
                        best, best_score = x, score
                if best and best_score >= 0.5:
                    cands = [best]  # same dropdown, different label
            if not cands:
                opts = ", ".join(o for o in f["options"][:3] if o)
                fname = (f["label"] or f.get("placeholder", "") or (f"dropdown with options: {opts}" if f["kind"] == "select" and opts else "")
                         or (f"{f['kind']} named '{f['name']}'" if f.get("name") else f"{f['kind']} (no visible label)"))
                shown = f["label"] or (f"options: {opts}" if f["kind"] == "select" and opts else (f"name: {f['name']}" if f.get("name") else ""))
                title_name = f"'{shown}'" if shown else "(no visible label)"
                self._add(ctx, "Form Fields", f"Field missing: {f['kind']} {title_name}", "HIGH", "MISSING",
                          f"{f['kind']} {title_name}", "NOT FOUND", "Input field exists on Old but not on New.",
                          "Add the missing field.",
                          marks=self._el_marks("old", [f], "Field missing on New portal", name=fname))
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
                              "Restore options and ordering to match Old.",
                              marks=self._el_marks("old", [f], "Dropdown options differ on New portal", name=f["label"] or "dropdown")
                                    + self._el_marks("new", [m], "Dropdown options differ from Old portal", name=f["label"] or "dropdown"))

    @staticmethod
    def _order_marks(order_diffs: List[str], marks_for) -> List[Dict[str, str]]:
        """Outline the first few items that sit in a different position on each portal."""
        old_l, new_l = [], []
        for d in order_diffs[:6]:
            m = re.search(r"old '(.*)' / new '(.*)'", d)
            if m:
                old_l.append(m.group(1)); new_l.append(m.group(2))
        return marks_for("old", old_l, "Item is in a different position on New", 6) + marks_for("new", new_l, "Item is in a different position than on Old", 6)

    def compare_list_area(self, area: str, old: List[Dict[str, Any]], new: List[Dict[str, Any]], ctx: Dict[str, Any],
                          severity: str = "HIGH", mask_digits: bool = False, scope: str = "", text_fallback: bool = True):
        title = f"{area} '{scope}'" if scope else area
        new, renames = align_by_href(old, new, self.old_base, self.new_base)
        old_by, new_by = defaultdict(list), defaultdict(list)
        for x in old:
            old_by[_label_key(x["text"])].append(x)
        for x in new:
            new_by[_label_key(x["text"])].append(x)

        def marks_for(side: str, labels: List[str], note: str, limit: int = 12) -> List[Dict[str, str]]:
            by = old_by if side == "old" else new_by
            found = [by[_label_key(l)][0] for l in labels if by.get(_label_key(l))]
            rest = [l for l in labels if not by.get(_label_key(l))]
            return self._el_marks(side, found, note, limit=limit) + self._label_marks(side, rest[:3], note)

        if renames:
            rn = [o for o, _ in renames]   # aligned items carry the Old wording, so both sides are found under it
            self._add(ctx, area, f"{title}: {len(renames)} label(s) reworded (same link target)", "LOW", "RENAMED",
                      _short([o for o, _ in renames], 6), _short([n for _, n in renames], 6),
                      "Same links with different wording, e.g. translated or rebranded.", "Confirm the wording change is intended.",
                      [f"'{o}' -> '{n}'" for o, n in renames],
                      marks=marks_for("old", rn, "Wording differs on New portal", 6) + marks_for("new", rn, "Wording differs from Old portal", 6))
        res = compare_order([x["text"] for x in old], [x["text"] for x in new], mask_digits)
        if text_fallback:
            res["missing"] = [m for m in res["missing"] if not self._present("new", m)]
            res["added"] = [a for a in res["added"] if not self._present("old", a)]
        old_visible = {_label_key(x["text"]): x.get("visible", True) for x in old}
        unseen = [m for m in res["missing"] if not old_visible.get(_label_key(m), True)]
        if unseen:
            res["missing"] = [m for m in res["missing"] if m not in unseen]
            self._add(ctx, area, f"{title}: {len(unseen)} hidden item(s) of Old not found on New", "LOW", "HIDDEN_MISSING",
                      _short(unseen, 6), "NOT FOUND",
                      "Items in the Old page's markup that a user cannot see without opening a menu; not on the New page.",
                      "Open the menus on both portals to confirm.", unseen)
        if res["missing"]:
            self._add(ctx, area, f"{title}: {len(res['missing'])} item(s) missing", severity, "MISSING",
                      f"{len(old)} items", f"{len(new)} items", f"Missing in New: {_short(res['missing'])}",
                      "Restore the missing items.", res["missing"],
                      marks=marks_for("old", res["missing"], f"{area}: missing on New portal"))
        if res["order_diffs"]:
            self._add(ctx, area, f"{title}: order differs from Old ({res['moved']} item(s) out of place)", "MEDIUM", "ORDER_MISMATCH",
                      _short([d.split(" / ")[0].replace("position ", "#") for d in res["order_diffs"]], 6),
                      _short([d.split(" / ")[1] for d in res["order_diffs"]], 6),
                      f"Sequence differs. {_short(res['order_diffs'], 6)}",
                      "Re-order items to match the Old portal.", res["order_diffs"],
                      marks=self._order_marks(res["order_diffs"], marks_for))
        if res["added"]:
            self._add(ctx, area, f"{title}: {len(res['added'])} new item(s) in New", "INFO", "ADDED",
                      "-", _short(res["added"]), "Items present only on New (allowed enhancement).", "No action.", res["added"],
                      marks=marks_for("new", res["added"], f"{area}: only on New portal"))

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
                      "Add the missing column(s).", res["missing"],
                      marks=self._el_marks("old", [h for h in ot["headers"] if h["text"] in res["missing"]], "Column missing on New portal"))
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

    # ---------- confirmation / evidence helpers ----------
    async def _collect(self, run: Callable[[], Awaitable[Any]]):
        sink: List[Dict[str, Any]] = []
        previous, self._sink = self._sink, sink
        try:
            result = await run()
        finally:
            self._sink = previous
        return sink, result

    async def _confirmed(self, label: str, run: Callable[[], Awaitable[Any]], reload_pages: Callable[[], Awaitable[Any]]):
        """Runs a check. If it reports real findings, reloads both pages and runs it once more; only findings that
        reproduce are kept (flaky timing / transient content never reaches the report)."""
        saved = (set(self.hover_done), set(self.lang_reported), len(self.functional), set(self.menus_done))
        sink, result = await self._collect(run)
        real = [f for f in sink if f["status"] != "ADDED"]
        if not self.confirm or not real:
            self.findings.extend(sink)
            return result

        self.hover_done, self.lang_reported, self.menus_done = set(saved[0]), set(saved[1]), set(saved[3])
        del self.functional[saved[2]:]
        await reload_pages()
        sink2, result = await self._collect(run)
        reproduced = {_fkey(f) for f in sink2}
        for f in sink:
            if f["status"] == "ADDED" or _fkey(f) in reproduced:
                if f["status"] != "ADDED":
                    f["confidence"] = "CONFIRMED"
                self.findings.append(f)
            else:
                self.suppressed.append({"area": f["area"], "check": f["check"], "page": f["page_new"], "step": label})
                self._log(f"Suppressed non-reproducible finding ({label}): {f['check'][:90]}")
        return result

    _HIGHLIGHT_JS = r"""([marks, color, base, mainDocW]) => {
      const norm = s => (s || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
      const txtKey = e => ((e.innerText || e.textContent || e.value || '') + '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '').slice(0, 30);
      const sx = window.scrollX, sy = window.scrollY;
      const inFrame = !!base;
      const docW = inFrame ? mainDocW : Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0);
      // page coordinates of an element (inside an iframe: the iframe's own position is added)
      const rectOf = e => { const r = e.getBoundingClientRect(); return inFrame
        ? { x: Math.round(r.left + base.x), y: Math.round(r.top + base.y), w: Math.round(r.width), h: Math.round(r.height) }
        : { x: Math.round(r.left + sx), y: Math.round(r.top + sy), w: Math.round(r.width), h: Math.round(r.height) }; };
      const landmark = e => e.closest('header,#header,.header') ? 'header' : e.closest('nav,.navbar,.mod_navigation') ? 'nav' : e.closest('footer,#footer,.footer') ? 'footer' : 'main';
      const landmarks = {};
      if (!inFrame) [['header', 'header,#header,.header'], ['nav', 'nav,.navbar,.mod_navigation'], ['footer', 'footer,#footer,.footer'], ['main', 'main,#main,.main,[role=main]']].forEach(([k, q]) => {
        const e = document.querySelector(q); if (e) { const r = rectOf(e); if (r.w > 10 && r.h > 10) landmarks[k] = r; } });
      window.__qaHl = window.__qaHl || [];
      const byKey = new Map(marks.map(m => [m.k, m]));
      const hits = new Map();   // mark key -> element
      const usable = e => { const r = e.getBoundingClientRect(); if (r.width < 6 || r.height < 6) return false;
        return !inFrame || (r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth); };
      // 1) exact: css selector, or the element's position in the page (verified by its text so a changed page is not mis-outlined)
      marks.forEach(m => {
        let e = null;
        try { if (m.sel) e = document.querySelector(m.sel); else if (m.path) e = document.querySelector(m.path); } catch (x) {}
        if (e && m.path && m.txt && txtKey(e) !== m.txt) e = null;
        if (e && usable(e)) hits.set(m.k, e);
      });
      // 2) fallback: find the element by its visible text / label
      const textMarks = new Map(marks.filter(m => !hits.has(m.k) && !m.sel && m.label && !m.label.startsWith('(')).map(m => [norm(m.label), m.k]));
      if (textMarks.size) {
        const cands = [];
        document.querySelectorAll('a,button,input,select,textarea,[role=button],[role=tab],h1,h2,h3,h4,h5,th,td,label,li,span,p,option,summary').forEach(e => {
          const t = norm(e.innerText || e.textContent || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || e.getAttribute('placeholder') || '');
          const k = t && textMarks.get(t);
          if (!k || hits.has(k)) return;
          const r = e.getBoundingClientRect();
          if (r.width * r.height > 120000 || !usable(e)) return;
          cands.push([k, e]);
        });
        cands.forEach(([k, e]) => { if (!hits.has(k) && !cands.some(([k2, e2]) => e2 !== e && k2 === k && e.contains(e2))) hits.set(k, e); });
      }
      const found = [];
      let total = 0;
      hits.forEach((e, k) => {
        if (total >= 40) return;
        const m = byKey.get(k);
        const r = e.getBoundingClientRect();
        window.__qaHl.push([e, e.style.outline, e.style.outlineOffset, e.style.backgroundColor]);
        e.style.outline = '3px solid ' + color; e.style.outlineOffset = '2px'; e.style.backgroundColor = color + '33';
        const b = document.createElement('div');
        b.setAttribute('data-qa-badge', '1');
        b.textContent = String(m.n);
        b.style.cssText = 'position:absolute;z-index:2147483646;pointer-events:none;font:700 13px/18px Arial,sans-serif;color:#fff;background:' + color +
          ';min-width:18px;height:18px;text-align:center;border-radius:9px;padding:0 4px;box-shadow:0 0 0 2px #fff;left:' + (r.left + sx - 8) + 'px;top:' + (r.top + sy - 12) + 'px;';
        document.body.appendChild(b);
        const er = rectOf(e);
        const cw = Math.min(docW, Math.max(620, er.w + 240)), ch = Math.max(240, er.h + 220);
        const cx = Math.max(0, Math.min(docW - cw, er.x + er.w / 2 - cw / 2)), cy = Math.max(0, er.y - 90);
        found.push({ n: m.n, k, rect: er, ctx: { x: Math.round(cx), y: Math.round(cy), w: Math.round(cw), h: Math.round(ch) }, lm: inFrame ? 'main' : landmark(e) });
        total++;
      });
      return { found, landmarks, docW };
    }"""
    _CLEAR_HIGHLIGHT_JS = """() => {
      (window.__qaHl || []).forEach(([e, o, f, b]) => { e.style.outline = o; e.style.outlineOffset = f; e.style.backgroundColor = b; });
      window.__qaHl = [];
      document.querySelectorAll('[data-qa-badge]').forEach(b => b.remove());
    }"""

    def _numbered_marks(self, side: str) -> List[Dict[str, Any]]:
        marks = []
        for h in self._hl[side][:25]:
            marks.append({"n": len(marks) + 1, "k": h["k"], "label": h["label"], "note": h["note"], "sel": h.get("sel", ""),
                          "path": h.get("path", ""), "frame": h.get("frame", "page"), "txt": h.get("txt", "")})
        return marks

    async def _outline_marks(self, page: Page, marks: List[Dict[str, Any]], color: str) -> Dict[str, Any]:
        """Outlines + numbers every mark in the page and its iframes; returns where each one is (page coordinates)."""
        by_frame: Dict[str, List[Dict[str, Any]]] = {"page": []}
        for m in marks:
            by_frame.setdefault(m.get("frame") or "page", []).append(m)
        info: Dict[str, Any] = {"found": [], "landmarks": {}, "docW": 0}
        for source, group in by_frame.items():
            if source != "page" and not group:
                continue
            try:
                frame = page.main_frame if source == "page" else self._frame(page, source)
                if frame is None:
                    continue
                base = None
                if source != "page":
                    handle = await frame.frame_element()
                    base = await handle.evaluate("e => { const r = e.getBoundingClientRect(); return { x: r.left + window.scrollX + e.clientLeft, y: r.top + window.scrollY + e.clientTop }; }")
                res = await frame.evaluate(self._HIGHLIGHT_JS, [group, color, base, info["docW"] or 1366])
                info["found"].extend(res["found"])
                if source == "page":
                    info["landmarks"], info["docW"] = res["landmarks"], res["docW"]
            except Exception:
                continue
        return info

    async def _shoot_pair(self, page_old: Page, page_new: Page, index: int) -> Optional[Dict[str, Any]]:
        """Full-page screenshots of both pages. Every element a finding refers to gets a numbered outline (red on Old,
        green on New). The result also carries each mark's coordinates and the page's header/nav/footer regions so the
        dashboard can make the numbers clickable and crop a zoomed Old-vs-New view for any single difference."""
        if not self.evidence_dir:
            return None
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        names = {"old": f"pair{index:02d}_old.jpg", "new": f"pair{index:02d}_new.jpg"}
        clean = {"old": f"pair{index:02d}_old_clean.jpg", "new": f"pair{index:02d}_new_clean.jpg"}
        out: Dict[str, Any] = {**names, "old_clean": clean["old"], "new_clean": clean["new"]}
        try:
            for side, page, color in (("old", page_old, "#e5002b"), ("new", page_new, "#1a9c3c")):
                marks = self._numbered_marks(side)
                await banner_visible(page, False)
                try:
                    await page.main_frame.evaluate(LAYOUT_JS)   # re-tag layout components after the reload
                except Exception:
                    pass
                info: Dict[str, Any] = {"found": [], "landmarks": {}, "docW": 0}
                try:   # outline-free copy: the zoom view draws only the outline of the difference being shown
                    await page.screenshot(path=str(self.evidence_dir / clean[side]), full_page=True, type="jpeg", quality=80, timeout=25000)
                except Exception:
                    out.pop(f"{side}_clean", None)
                info = await self._outline_marks(page, marks, color)
                await page.screenshot(path=str(self.evidence_dir / names[side]), full_page=True, type="jpeg", quality=72, timeout=25000)
                for fr in page.frames:
                    try:
                        await fr.evaluate(self._CLEAR_HIGHLIGHT_JS)
                    except Exception:
                        pass
                await banner_visible(page, True)
                found = {f["k"]: f for f in info["found"]}
                out[f"marks_{side}"] = [{**m, "found": m["k"] in found, **({"rect": found[m["k"]]["rect"], "ctx": found[m["k"]]["ctx"], "lm": found[m["k"]]["lm"]} if m["k"] in found else {})}
                                        for m in marks]
                out[f"landmarks_{side}"] = info["landmarks"]
            return out
        except Exception:
            return None

    # ---------- public entry ----------
    async def compare_page_pair(self, page_old: Page, page_new: Page, old_url: str, new_url: str) -> Dict[str, Any]:
        ctx = {"old_url": old_url, "new_url": new_url}
        before = len(self.findings)
        await announce(page_old, f"Comparing page: {urlparse(old_url).path}", front=True)
        await announce(page_new, f"Comparing page: {urlparse(new_url).path}", front=True)

        (s_old, e_old), (s_new, e_new) = await self._load_pair(page_old, page_new, old_url, new_url)
        if e_old or e_new or (s_old and s_old >= 400) or (s_new and s_new >= 400):
            await page_old.wait_for_timeout(1500)  # one retry: transient 5xx/timeouts must not become BLOCKED findings
            (s_old, e_old), (s_new, e_new) = await self._load_pair(page_old, page_new, old_url, new_url)
        if e_old or e_new or (s_old and s_old >= 400) or (s_new and s_new >= 400):
            self._add(ctx, "Page Load", "Page could not be compared", "HIGH", "BLOCKED",
                      f"HTTP {s_old}" if not e_old else e_old, f"HTTP {s_new}" if not e_new else e_new,
                      "One of the pages returned an error, so element-level parity could not be verified (NOT TESTED).",
                      "Fix page availability then re-run.")
            return {"tested": False, "findings": len(self.findings) - before}

        async def reload_pages():
            await self._load_pair(page_old, page_new, old_url, new_url)

        async def static_run():
            await self._step(page_old, page_new, "Comparing buttons, fields, tables, menus")
            fo, fn = await self.extract_fingerprint(page_old), await self.extract_fingerprint(page_new)
            if "applications" in urlparse(old_url).path.lower():
                # catalog cards are validated by the dedicated catalog comparison, not as generic links/headings
                for data in (fo, fn):
                    data["content_links"] = [x for x in data["content_links"] if not x.get("card")]
                    data["headings"] = [x for x in data["headings"] if not x.get("card")]
            self._hl = {"old": [], "new": []}
            self._blob = {"old": _n(fo.get("text", "")), "new": _n(fn.get("text", ""))}
            self.compare_controls(fo["controls"], fn["controls"], ctx,
                                  new_links=fn["navigation"] + fn["footer"] + fn["content_links"])
            self.compare_fields(fo["fields"], fn["fields"], ctx)
            self.compare_layout(fo.get("layout", []), fn.get("layout", []), ctx)
            pairs = self.compare_tables(fo["tables"], fn["tables"], ctx)
            self.compare_list_area("Navigation Menu", fo["navigation"], fn["navigation"], ctx)
            self.compare_list_area("Content Links", fo["content_links"], fn["content_links"], ctx, severity="MEDIUM", mask_digits=True)
            self.compare_list_area("Headings", fo["headings"], fn["headings"], ctx, severity="MEDIUM", mask_digits=True)
            self.compare_list_area("Footer Links", fo["footer"], fn["footer"], ctx, severity="LOW", mask_digits=True)
            return fo, fn, pairs

        fo, fn, pairs = await self._confirmed("static comparison", static_run, reload_pages)

        if pairs:
            await self._step(page_old, page_new, "Testing column sorting on both portals")
            await self._confirmed("sorting", lambda: self.test_sorting(page_old, page_new, pairs, ctx), reload_pages)
        await self._step(page_old, page_new, "Testing refresh button")
        await self.test_refresh(page_old, page_new, fo, fn, ctx)
        await self._step(page_old, page_new, "Checking page language")
        await self._confirmed("language", lambda: check_language(self, page_old, page_new, ctx), reload_pages)
        await self._step(page_old, page_new, "Opening dropdown menus on both portals")
        from core.menu_check import check_menus  # imported here: menu_check itself uses helpers from this module
        self._menu_evidence = []
        await self._confirmed("menus", lambda: check_menus(self, page_old, page_new, ctx), reload_pages)
        await self._step(page_old, page_new, "Checking hover states")
        include_menus = self.pairs_compared < 2
        await self._confirmed("hover", lambda: check_hover(self, page_old, page_new, ctx, include_menus), reload_pages)
        self.pairs_compared += 1

        # Screenshots last, on freshly loaded pages, so every finding (language, hover, ...) has its elements marked.
        await self._step(page_old, page_new, "Capturing screenshots")
        await reload_pages()
        evidence = await self._shoot_pair(page_old, page_new, self.pairs_compared - 1)

        mine = self.findings[before:]
        real = [f for f in mine if f["status"] != "ADDED"]
        if evidence:
            for f in real:
                f["evidence"] = {"old": evidence["old"], "new": evidence["new"]}
            self.page_evidence.append({
                "index": self.pairs_compared - 1, "old_url": old_url, "new_url": new_url,
                "old": evidence["old"], "new": evidence["new"],
                "old_clean": evidence.get("old_clean"), "new_clean": evidence.get("new_clean"),
                "marks_old": evidence["marks_old"], "marks_new": evidence["marks_new"],
                "landmarks_old": evidence.get("landmarks_old", {}), "landmarks_new": evidence.get("landmarks_new", {}),
                "marked_old": sum(1 for m in evidence["marks_old"] if m["found"]),
                "marked_new": sum(1 for m in evidence["marks_new"] if m["found"]), "findings": len(real),
                "menus": list(self._menu_evidence)})
        return {"tested": True, "findings": len(mine), "iframes_old": fo["frames"], "iframes_new": fn["frames"]}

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
                            await wait_for_stable(page, 3000)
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
                    await wait_for_stable(page, 3000)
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

    # ---------- catalog sort alignment ----------
    # Old defaults to a per-user "Mostly visited" order, New to alphabetical: comparing those orders is meaningless.
    _SORT_JS = r"""(rx) => {
      const re = new RegExp(rx, 'i');
      for (const sel of document.querySelectorAll('select')) {
        const opt = Array.from(sel.options).find(o => re.test(o.textContent));
        if (!opt) continue;
        const cur = sel.options[sel.selectedIndex];
        const before = cur ? cur.textContent.trim() : '';
        sel.value = opt.value;
        sel.dispatchEvent(new Event('input', {bubbles: true}));
        sel.dispatchEvent(new Event('change', {bubbles: true}));
        return {before, after: opt.textContent.trim()};
      }
      return null;
    }"""

    async def apply_alphabetical_sort(self, page: Page) -> Optional[Dict[str, str]]:
        try:
            res = await page.evaluate(self._SORT_JS, r"alphabet|a\s*-\s*z|abecedn|az\b")
            if res:
                await wait_for_stable(page, 4000)
            return res
        except Exception:
            return None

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
        if self.align_sort:
            await self.apply_alphabetical_sort(page_old)
            await self.apply_alphabetical_sort(page_new)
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
                await wait_for_stable(page_old, 3000)
                await wait_for_stable(page_new, 3000)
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

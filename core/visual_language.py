"""
Visual State & Language Consistency checks
- Hover parity: every matched control (and the items inside opened dropdown menus, e.g. the account menu)
  is hovered on BOTH portals; computed background/text/border colour, underline, cursor and shadow are compared.
- Language consistency: every visible UI string (including hidden dropdown / offcanvas / modal text, placeholders,
  titles, aria-labels and select options) is language-detected and compared with the page's dominant language,
  its <html lang>, and the Old portal. Catches e.g. a German "Konto-Einstellungen" on a Hungarian page.
"""

import colorsys
import re
from collections import Counter
from typing import Any, Dict, List, Optional

from playwright.async_api import Page

try:
    from langdetect import DetectorFactory, detect_langs
    DetectorFactory.seed = 0
    LANGDETECT_OK = True
except Exception:  # pragma: no cover
    LANGDETECT_OK = False

LANG_NAMES = {
    "de": "German", "en": "English", "hu": "Hungarian", "fr": "French", "es": "Spanish", "it": "Italian",
    "pl": "Polish", "cs": "Czech", "sk": "Slovak", "ro": "Romanian", "bg": "Bulgarian", "hr": "Croatian",
    "sl": "Slovenian", "sv": "Swedish", "da": "Danish", "no": "Norwegian", "fi": "Finnish", "nl": "Dutch",
    "pt": "Portuguese", "el": "Greek", "tr": "Turkish", "ru": "Russian", "uk": "Ukrainian", "lt": "Lithuanian",
    "lv": "Latvian", "et": "Estonian", "ca": "Catalan", "af": "Afrikaans",
}


def lang_name(code: str) -> str:
    return LANG_NAMES.get(code, code)


# Languages a Mazda portal can plausibly show; rarer detections on short strings are almost always personal names.
UI_LANGS = set(LANG_NAMES) - {"af", "ca"}


def _n(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").lower())


def _parse_color(value: str):
    nums = re.findall(r"[\d.]+", value or "")
    if len(nums) < 3:
        return None
    r, g, b = (float(x) for x in nums[:3])
    a = float(nums[3]) if len(nums) > 3 else 1.0
    return r, g, b, a


def color_name(value: str) -> str:
    c = _parse_color(value)
    if not c:
        return value or "none"
    r, g, b, a = c
    if a == 0:
        return "transparent"
    h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    hue = h * 360
    if l < 0.1:
        base = "black"
    elif l > 0.93 and s < 0.25:
        base = "white"
    elif s < 0.12:
        base = "light grey" if l > 0.65 else ("grey" if l > 0.35 else "dark grey")
    elif hue < 15 or hue >= 345:
        base = "red" if l > 0.3 else "dark red"
    elif hue < 45:
        base = "brown" if l < 0.55 else "orange"
    elif hue < 70:
        base = "gold" if l < 0.6 else "yellow"
    elif hue < 165:
        base = "green"
    elif hue < 200:
        base = "teal"
    elif hue < 255:
        base = "navy blue" if l < 0.28 else "blue"
    elif hue < 290:
        base = "purple"
    else:
        base = "pink"
    return f"{base} ({'rgb(%d, %d, %d)' % (r, g, b)})"


def _far(a: str, b: str, tol: int = 40) -> bool:
    ca, cb = _parse_color(a), _parse_color(b)
    if not ca or not cb:
        return a != b
    if ca[3] == 0 and cb[3] == 0:
        return False
    return sum(abs(x - y) for x, y in zip(ca[:3], cb[:3])) > tol or (ca[3] == 0) != (cb[3] == 0)


def _short(items: List[str], limit: int = 10) -> str:
    items = [i for i in items if i]
    extra = len(items) - limit
    return "; ".join(items[:limit]) + (f"; ... (+{extra} more)" if extra > 0 else "")


# ---------------------------------------------------------------- language
TEXT_JS = r'''() => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const skip = 'script,style,noscript,code,pre,svg,textarea,[translate=no],.notranslate';
  const cards = '.ce_ctshoverbox,.isotope-item,.application,.app-card,[class*="hoverbox"]';
  const vis = e => !!(e.getClientRects && e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
  const menu = e => !!e.closest('.dropdown-menu,.offcanvas,.modal,[role=menu],[role=dialog]');
  const regionOf = e => {
    if (e.closest('header,#header,.header')) return 'header';
    if (e.closest('nav,.navbar,.mod_navigation')) return 'navigation';
    if (e.closest('footer,#footer,.footer')) return 'footer';
    if (e.closest('.dropdown-menu,[role=menu]')) return 'dropdown menu';
    if (e.closest('.offcanvas')) return 'side drawer';
    if (e.closest('.modal,[role=dialog]')) return 'dialog';
    if (e.closest('button,.btn,[role=button]')) return 'button';
    if (e.closest('label,th,option,select,input,legend')) return 'form / table';
    return 'content';
  };
  const out = [];
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = w.nextNode())) {
    const el = n.parentElement;
    if (!el || el.closest(skip) || el.closest(cards)) continue;
    const t = norm(n.textContent);
    if (t.length < 4) continue;
    if (!vis(el) && !menu(el)) continue;
    out.push({ text: t, region: regionOf(el), hidden_menu: !vis(el) });
  }
  document.querySelectorAll('[placeholder],[title],[aria-label],option').forEach(el => {
    if (el.closest(skip) || el.closest(cards)) return;
    const t = norm(el.tagName === 'OPTION' ? el.textContent : (el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('aria-label')));
    if (t.length >= 4) out.push({ text: t, region: el.tagName === 'OPTION' ? 'form / table' : 'attribute (tooltip/placeholder)', hidden_menu: false });
  });
  return { lang: document.documentElement.lang || '', items: out };
}'''


def _detect(text: str):
    try:
        res = detect_langs(text)
        return res[0].lang, res[0].prob
    except Exception:
        return None, 0.0


def _dominant(items: List[Dict[str, Any]]) -> Optional[str]:
    weight: Counter = Counter()
    for it in items:
        if len(it["text"].split()) < 3:
            continue
        lang, prob = _detect(it["text"])
        if lang and prob >= 0.8:
            weight[lang] += len(it["text"])
    return weight.most_common(1)[0][0] if weight else None


async def _collect_texts(page: Page) -> Dict[str, Any]:
    merged = {"lang": "", "items": []}
    for frame in page.frames:
        if frame != page.main_frame and (not frame.url or frame.url == "about:blank"):
            continue
        try:
            data = await frame.evaluate(TEXT_JS)
        except Exception:
            continue
        if frame == page.main_frame:
            merged["lang"] = data["lang"]
        merged["items"].extend(data["items"])
    return merged


async def check_language(engine, page_old: Page, page_new: Page, ctx: Dict[str, Any]):
    if not LANGDETECT_OK:
        engine.functional.append({"test_name": "Language consistency", "target_page": ctx["new_url"], "status": "NOT_TESTED",
                                  "evidence": "Python package 'langdetect' is not installed (pip install langdetect)."})
        return
    old, new = await _collect_texts(page_old), await _collect_texts(page_new)
    dom_old, dom_new = _dominant(old["items"]), _dominant(new["items"])
    html_new = (new["lang"] or "").split("-")[0].lower()
    old_texts = {_n(i["text"]) for i in old["items"]}

    if dom_old and dom_new and dom_old != dom_new:
        engine._add(ctx, "Language", f"Page language differs: Old is {lang_name(dom_old)}, New is {lang_name(dom_new)}", "HIGH", "DIFFERENT",
                    lang_name(dom_old), lang_name(dom_new),
                    "The dominant language of the New page differs from the Old page.", "Check the language/locale configuration of the page.")
    if dom_new and html_new and html_new != dom_new:
        engine._add(ctx, "Language", f"<html lang='{new['lang']}'> does not match the visible language ({lang_name(dom_new)})", "MEDIUM", "DIFFERENT",
                    "-", f"lang='{new['lang']}' / text is {lang_name(dom_new)}",
                    "The declared page language disagrees with the displayed text (affects accessibility and translation tools).",
                    "Set the correct lang attribute.")

    target = dom_new or html_new or dom_old
    if not target:
        engine.functional.append({"test_name": "Language consistency", "target_page": ctx["new_url"], "status": "INCONCLUSIVE",
                                  "evidence": "Not enough text to determine the page language."})
        return

    flagged = 0
    seen_local = set()
    for it in new["items"]:
        text, key = it["text"], _n(it["text"])
        if not key or key in seen_local:
            continue
        seen_local.add(key)
        words = text.split()
        lang, prob = _detect(text)
        if not lang or lang == target or lang not in UI_LANGS:
            continue
        need = 0.95 if len(words) == 1 else 0.85
        if prob < need or (len(words) == 1 and len(text) < 8):
            continue
        if key in engine.lang_reported:
            continue
        engine.lang_reported.add(key)
        flagged += 1
        inherited = key in old_texts
        chrome = it["region"] != "content"
        engine._add(
            ctx, "Language", f"Text in {lang_name(lang)} on a {lang_name(target)} page: '{text[:60]}'",
            "LOW" if inherited else ("HIGH" if chrome else "MEDIUM"), "LANGUAGE_MISMATCH",
            f"{lang_name(target)} expected" + (" (same text also on Old portal - inherited)" if inherited else " (Old portal does not show this text)"),
            f"{lang_name(lang)}: '{text[:80]}' [{it['region']}{', hidden menu' if it['hidden_menu'] else ''}]",
            f"UI text '{text[:80]}' in the {it['region']} is {lang_name(lang)} (confidence {round(prob * 100)}%) while the page is {lang_name(target)}.",
            "Provide the correct translation for this string.")
    engine.functional.append({
        "test_name": f"Language consistency ({lang_name(target)})", "target_page": ctx["new_url"],
        "status": "FAIL" if flagged else "PASS",
        "evidence": f"{len(seen_local)} distinct UI strings checked (incl. hidden menus/tooltips); {flagged} not in {lang_name(target)}."})


# ---------------------------------------------------------------- hover
TAG_JS = r'''(rootSel) => {
  document.querySelectorAll('[data-qa-h]').forEach(e => e.removeAttribute('data-qa-h'));
  const root = rootSel ? document.querySelector(rootSel) : document.body;
  if (!root) return [];
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 2 && r.height > 2 && getComputedStyle(e).visibility !== 'hidden'; };
  const regionOf = e => e.closest('.dropdown-menu') ? 'dropdown menu' : e.closest('header,#header,.header') ? 'header' :
    e.closest('nav,.navbar,.mod_navigation') ? 'navigation' : e.closest('footer,#footer,.footer') ? 'footer' : 'content';
  const labelOf = e => {
    let t = norm(e.innerText || e.textContent) || e.getAttribute('aria-label') || e.getAttribute('title') || e.value || '';
    if (!t && e.tagName === 'A' && e.href) { try { t = new URL(e.href).hostname.replace(/^www\./, ''); } catch (x) {} }
    if (!t) { const i = e.querySelector('i,svg'); t = i ? ((i.getAttribute('class') || '').split(/\s+/).pop() || '') : ''; }
    return t.slice(0, 60);
  };
  const sel = 'button, a[href], [role=button], [role=tab], .btn, input[type=submit], input[type=button], [data-bs-toggle], .nav-link, .dropdown-item, summary';
  const items = [];
  Array.from(root.querySelectorAll(sel)).forEach(e => {
    if (!vis(e) || items.length >= 40) return;
    const label = labelOf(e);
    if (!label) return;
    e.setAttribute('data-qa-h', String(items.length));
    items.push({ i: items.length, label, region: regionOf(e) });
  });
  return items;
}'''

STYLE_JS = r'''e => { const s = getComputedStyle(e);
  return { bg: s.backgroundColor, color: s.color, border: s.borderTopColor, deco: s.textDecorationLine,
           shadow: s.boxShadow, cursor: s.cursor, opacity: s.opacity, transform: s.transform }; }'''

PROPS = ("bg", "color", "border", "deco", "shadow", "opacity", "transform")


def _changes(before: Dict[str, str], after: Dict[str, str]) -> Dict[str, str]:
    return {p: after[p] for p in PROPS if before.get(p) != after.get(p)}


def _describe(before: Dict[str, str], after: Dict[str, str]) -> str:
    ch = _changes(before, after)
    if not ch:
        return "no visible change"
    parts = []
    names = {"bg": "background", "color": "text colour", "border": "border colour", "deco": "text-decoration"}
    for p, v in ch.items():
        if p in ("bg", "color", "border"):
            parts.append(f"{names[p]} {color_name(before[p]).split(' ')[0]} -> {color_name(v)}")
        elif p in names:
            parts.append(f"{names[p]} {before[p]} -> {v}")
        else:
            parts.append(f"{p} changed")
    return "; ".join(parts)


async def _snapshot(page: Page, idx: int, hover: bool, scope_root: str = "") -> Optional[Dict[str, str]]:
    loc = page.locator(f'[data-qa-h="{idx}"]').first
    try:
        if hover:
            await loc.hover(timeout=1500)
            await page.wait_for_timeout(450)
        else:
            await page.mouse.move(2, 2)
            await page.wait_for_timeout(250)
        return await loc.evaluate(STYLE_JS)
    except Exception:
        return None


async def _hover_scan(engine, page_old: Page, page_new: Page, ctx: Dict[str, Any], root_old: str, root_new: str, stats: Dict[str, int]):
    items_old = await page_old.evaluate(TAG_JS, root_old)
    items_new = await page_new.evaluate(TAG_JS, root_new)
    pool: Dict[str, List[Dict[str, Any]]] = {}
    for it in items_new:
        pool.setdefault(_n(it["label"]), []).append(it)
    for o in items_old[:30]:
        key = (_n(o["label"]), o["region"])
        if key in engine.hover_done or not _n(o["label"]):
            continue
        cands = pool.get(_n(o["label"]))
        if not cands:
            continue
        n = cands.pop(0)
        engine.hover_done.add(key)
        b_old = await _snapshot(page_old, o["i"], False)
        a_old = await _snapshot(page_old, o["i"], True)
        b_new = await _snapshot(page_new, n["i"], False)
        a_new = await _snapshot(page_new, n["i"], True)
        if not (b_old and a_old and b_new and a_new):
            stats["not_testable"] += 1
            continue
        stats["tested"] += 1
        label = f"'{o['label']}' ({o['region']})"
        ch_old, ch_new = _changes(b_old, a_old), _changes(b_new, a_new)
        if ch_old and not ch_new:
            stats["differ"] += 1
            engine._add(ctx, "Hover State", f"No hover effect on {label}", "MEDIUM", "HOVER_MISSING",
                        f"On hover: {_describe(b_old, a_old)}", "On hover: no visible change",
                        f"{label} reacts to mouse hover on the Old portal but not on the New portal.",
                        "Add the same :hover style as the Old portal.")
        elif ch_old and ch_new:
            diffs = []
            for p, nm in (("bg", "background"), ("color", "text colour"), ("border", "border colour")):
                if _far(a_old[p], a_new[p]) and (p in ch_old or p in ch_new):
                    diffs.append(f"{nm}: Old {color_name(a_old[p])} vs New {color_name(a_new[p])}")
            if diffs:
                stats["differ"] += 1
                engine._add(ctx, "Hover State", f"Different hover colour on {label}", "MEDIUM", "HOVER_DIFFERENT",
                            f"Hover: {_describe(b_old, a_old)}", f"Hover: {_describe(b_new, a_new)}",
                            "Hover colours differ: " + "; ".join(diffs), "Align hover colours with the Old portal.", diffs)
        if b_old["cursor"] == "pointer" and b_new["cursor"] != "pointer":
            stats["differ"] += 1
            engine._add(ctx, "Hover State", f"Cursor is not a pointer on {label}", "LOW", "DIFFERENT",
                        "cursor: pointer", f"cursor: {b_new['cursor']}", "Clickable control does not show the hand cursor.",
                        "Set cursor: pointer.")


async def check_hover(engine, page_old: Page, page_new: Page, ctx: Dict[str, Any], include_menus: bool):
    stats = {"tested": 0, "differ": 0, "not_testable": 0}
    try:
        await _hover_scan(engine, page_old, page_new, ctx, "", "", stats)
        if include_menus:
            toggle = '[data-bs-toggle="dropdown"], .dropdown-toggle'
            n_old, n_new = await page_old.locator(toggle).count(), await page_new.locator(toggle).count()
            for i in range(min(n_old, n_new, 3)):
                try:
                    t_old, t_new = page_old.locator(toggle).nth(i), page_new.locator(toggle).nth(i)
                    if not (await t_old.is_visible() and await t_new.is_visible()):
                        continue
                    await t_old.click(timeout=2000)
                    await t_new.click(timeout=2000)
                    await page_old.wait_for_timeout(500)
                    await page_new.wait_for_timeout(500)
                    await _hover_scan(engine, page_old, page_new, ctx, ".dropdown-menu.show", ".dropdown-menu.show", stats)
                    await t_old.click(timeout=2000)
                    await t_new.click(timeout=2000)
                except Exception:
                    stats["not_testable"] += 1
    except Exception as e:
        engine.functional.append({"test_name": "Hover state parity", "target_page": ctx["new_url"], "status": "NOT_TESTED",
                                  "evidence": f"Hover test aborted: {str(e)[:150]}"})
        return
    if stats["tested"] or stats["not_testable"]:
        engine.functional.append({
            "test_name": "Hover state parity", "target_page": ctx["new_url"],
            "status": "FAIL" if stats["differ"] else ("PASS" if stats["tested"] else "NOT_TESTED"),
            "evidence": f"{stats['tested']} control(s) hovered on both portals (incl. opened dropdown menus); {stats['differ']} difference(s); {stats['not_testable']} could not be hovered."})

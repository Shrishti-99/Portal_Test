"""
Dropdown / hover menu check.
Every dropdown trigger visible on the page is opened on BOTH portals (hover first, click as fallback), the revealed
items are read, and the two item lists are compared (wording-insensitive: matched by link target as well as label).
Menus are only visible while open, so a screenshot of both open menus is saved when they differ.
"""

import re
from typing import Any, Dict, List, Optional

from playwright.async_api import Page

from core.deep_parity import _label_key, href_key

MAX_MENUS = 8

LIST_TRIGGERS_JS = r"""() => {
  document.querySelectorAll('[data-qa-menu]').forEach(e => e.removeAttribute('data-qa-menu'));
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return r.width > 2 && r.height > 2 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const findBox = t => {
    let box = null;
    const ctl = t.getAttribute('aria-controls');
    if (ctl) box = document.getElementById(ctl);
    const sib = t.nextElementSibling;
    if (!box && sib && sib.matches('.dropdown-menu, ul, [role=menu], div')) box = sib;
    if (!box && t.parentElement) box = t.parentElement.querySelector(':scope > .dropdown-menu, :scope > ul, :scope > [role=menu], :scope > div');
    return box;
  };
  const explicit = '[data-bs-toggle="dropdown"], .dropdown-toggle, [aria-haspopup="true"], [aria-haspopup="menu"], [aria-expanded]';
  // structural detection: a visible link/button in the header/navigation that owns a collapsed container with >= 2 links
  const cands = Array.from(document.querySelectorAll(explicit + ', header a, header button, nav a, nav button, .navbar a, .navbar button'));
  const seen = new Set(), out = [];
  cands.forEach(e => {
    if (seen.has(e) || !vis(e) || out.length >= 12) return;
    seen.add(e);
    const box = findBox(e);
    if (!box || box.contains(e)) return;
    const links = box.querySelectorAll('a, [role=menuitem]').length;
    const isExplicit = e.matches(explicit);
    if (links < 2 || (!isExplicit && vis(box))) return;   // a plain always-visible list is not a dropdown
    const label = norm(e.innerText || e.textContent) || e.getAttribute('aria-label') || e.getAttribute('title') || '';
    const region = e.closest('header,#header,.header') ? 'header' : e.closest('nav,.navbar') ? 'navigation' : e.closest('footer') ? 'footer' : 'content';
    e.setAttribute('data-qa-menu', String(out.length));
    out.push({ i: out.length, label: label.slice(0, 60), region, href: e.href || '' });
  });
  return out;
}"""

READ_MENU_JS = r"""(t) => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return r.width > 2 && r.height > 2 && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0'; };
  let box = null;
  const ctl = t.getAttribute('aria-controls');
  if (ctl) box = document.getElementById(ctl);
  const sibling = t.nextElementSibling;
  if (!box && sibling && sibling.matches('.dropdown-menu, ul, [role=menu], div')) box = sibling;
  if (!box && t.parentElement) box = t.parentElement.querySelector(':scope > .dropdown-menu, :scope > ul, :scope > [role=menu], :scope > div');
  if (!box) return { found: false, open: false, items: [], rect: null };
  const items = Array.from(box.querySelectorAll('a, button, [role=menuitem]')).filter(vis).map(a => ({
    text: norm(a.innerText || a.textContent) || a.getAttribute('aria-label') || a.getAttribute('title') || '',
    href: a.href || '', visible: true })).filter(x => x.text);
  const tr = t.getBoundingClientRect(), br = box.getBoundingClientRect();
  const x = Math.min(tr.left, br.left), y = Math.min(tr.top, br.top);
  const rect = { x, y, w: Math.max(tr.right, br.right) - x, h: Math.max(tr.bottom, br.bottom) - y };
  return { found: true, open: vis(box) && items.length > 0, items, rect };
}"""


async def _open_and_read(page: Page, idx: int) -> Dict[str, Any]:
    loc = page.locator(f'[data-qa-menu="{idx}"]').first
    out: Dict[str, Any] = {"found": False, "open": False, "items": [], "rect": None, "how": ""}
    try:
        await loc.scroll_into_view_if_needed(timeout=2000)
        await loc.hover(timeout=2500)
        await page.wait_for_timeout(450)
        out = {**await loc.evaluate(READ_MENU_JS), "how": "hover"}
        if not out["open"]:
            await loc.click(timeout=2500)
            await page.wait_for_timeout(450)
            out = {**await loc.evaluate(READ_MENU_JS), "how": "click"}
    except Exception as e:
        out["error"] = str(e)[:120]
    return out


async def _close(page: Page, idx: int):
    try:
        await page.keyboard.press("Escape")
        await page.mouse.move(2, 2)
        loc = page.locator(f'[data-qa-menu="{idx}"]').first
        if (await loc.evaluate(READ_MENU_JS)).get("open"):
            await loc.click(timeout=1500)
            await page.mouse.move(2, 2)
    except Exception:
        pass


async def _shoot(page: Page, rect: Optional[Dict[str, float]], path) -> bool:
    if not rect:
        return False
    vp = page.viewport_size or {"width": 1366, "height": 850}
    x, y = max(0, rect["x"] - 20), max(0, rect["y"] - 20)
    w, h = min(vp["width"] - x, rect["w"] + 40), min(vp["height"] - y, rect["h"] + 40)
    if w < 10 or h < 10:
        return False
    try:
        await page.screenshot(path=str(path), clip={"x": x, "y": y, "width": w, "height": h}, type="jpeg", quality=75, timeout=8000)
        return True
    except Exception:
        return False


def _key(trigger: Dict[str, Any]) -> str:
    return _label_key(trigger["label"]) or ("href:" + href_key(trigger.get("href", "")))


async def check_menus(engine, page_old: Page, page_new: Page, ctx: Dict[str, Any]):
    """Opens matching dropdown triggers on both pages and compares their items."""
    engine._menu_evidence = []   # a confirmation re-run must not append the same screenshots twice
    try:
        trig_old = await page_old.evaluate(LIST_TRIGGERS_JS)
        trig_new = await page_new.evaluate(LIST_TRIGGERS_JS)
    except Exception as e:
        engine.functional.append({"test_name": "Dropdown menus", "target_page": ctx["new_url"], "status": "NOT_TESTED",
                                  "evidence": f"Could not enumerate dropdown triggers: {str(e)[:120]}"})
        return

    new_by_key: Dict[str, List[Dict[str, Any]]] = {}
    for t in trig_new:
        new_by_key.setdefault(_key(t), []).append(t)

    tested = compared_items = already_done = 0
    for t_old in trig_old[:MAX_MENUS]:
        key = _key(t_old)
        if not key:
            continue
        if key in engine.menus_done:
            already_done += 1
            continue
        pool = new_by_key.get(key) or []
        t_new = pool.pop(0) if pool else None
        label = t_old["label"] or "(icon menu)"
        if t_new is None:
            engine._add(ctx, "Dropdown Menus", f"Dropdown menu '{label}' ({t_old['region']}) not found on New", "HIGH", "MISSING",
                        f"Menu '{label}'", "NOT FOUND",
                        f"The dropdown menu '{label}' exists on the Old page but no matching menu trigger exists on the New page.",
                        "Restore the menu.", [label])
            engine.menus_done.add(key)
            continue

        old_menu = await _open_and_read(page_old, t_old["i"])
        new_menu = await _open_and_read(page_new, t_new["i"])
        engine.menus_done.add(key)
        if not old_menu["open"]:
            # Nothing revealed on Old: no baseline to compare against.
            await _close(page_old, t_old["i"]); await _close(page_new, t_new["i"])
            continue
        tested += 1
        compared_items += len(old_menu["items"])

        before = len(engine._sink if engine._sink is not None else engine.findings)
        if not new_menu["open"]:
            engine._add(ctx, "Dropdown Menus", f"Dropdown menu '{label}' ({t_old['region']}) shows no items on New", "HIGH", "DIFFERENT",
                        f"{len(old_menu['items'])} items when opened ({old_menu['how']})", "Menu does not open / is empty",
                        f"Opening '{label}' reveals {len(old_menu['items'])} item(s) on Old but nothing on New (tried hover and click).",
                        "Check that the menu opens and is populated.", [i["text"] for i in old_menu["items"]][:15])
        else:
            engine.compare_list_area("Dropdown Menus", old_menu["items"], new_menu["items"], ctx, severity="HIGH",
                                     scope=label, text_fallback=False)
        differs = len(engine._sink if engine._sink is not None else engine.findings) > before

        if differs and engine.evidence_dir:
            engine.evidence_dir.mkdir(parents=True, exist_ok=True)
            n = len(engine._menu_evidence)
            names = {"old": f"menu{engine.pairs_compared:02d}_{n}_old.jpg", "new": f"menu{engine.pairs_compared:02d}_{n}_new.jpg"}
            ok_old = await _shoot(page_old, old_menu.get("rect"), engine.evidence_dir / names["old"])
            ok_new = await _shoot(page_new, new_menu.get("rect"), engine.evidence_dir / names["new"])
            if ok_old and ok_new:
                found = (engine._sink if engine._sink is not None else engine.findings)[before:]
                summary = " | ".join(f["check"] + (f" \u2014 {', '.join(f['items'][:4])}" if f.get("items") else "")
                                     for f in found if f["status"] != "ADDED")
                engine._menu_evidence.append({"label": label, "summary": summary[:400], **names})
        await _close(page_old, t_old["i"])
        await _close(page_new, t_new["i"])

    if not tested and already_done and not (engine._sink or []):
        return  # every menu on this page was already compared on an earlier page
    engine.functional.append({
        "test_name": "Dropdown menus", "target_page": ctx["new_url"],
        "status": ("NOT_TESTED" if not tested else
                   "FAIL" if any(f["area"] == "Dropdown Menus" and f["status"] != "ADDED" for f in (engine._sink or [])) else "PASS"),
        "evidence": (f"{tested} menu(s) opened on both portals ({compared_items} item(s) read on Old); menus already compared on earlier pages are skipped."
                     if tested else "No dropdown menu that reveals items on the Old page was found on this page (or it was already compared on an earlier page).")})

"""
Contao backend driver (Playwright). Works on standard Contao DCA conventions: an edit form per record
(`?do=<module>[&table=<table>]&act=edit&id=<id>`), one control per field named/identified `ctrl_<field>`,
a `save` submit button and `.tl_error` validation messages.

Safety rules baked in:
- Only whitelisted modules/tables (see manifest) and only the edit/list views are ever opened - no delete/copy/toggle URLs.
- A field is written only if its control exists and is a plain widget (text, textarea, select, checkbox, radio).
  Hidden/picker widgets are written only when the manifest declares widget=hidden, and are always verified by read-back.
- Nothing is saved unless the caller asks; after saving the caller re-reads the record to verify the stored value.
"""

import asyncio
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from playwright.async_api import Page

from contao_config.manifest import RecordRef

FORM_SELECTOR = 'form.tl_edit_form, form[id^="tl_"]'

READ_JS = r"""(name) => {
  const root = document.querySelector('form.tl_edit_form, form[id^="tl_"]');
  if (!root) return { found: false, reason: 'no edit form' };
  const list = Array.from(root.querySelectorAll('[name="' + name + '"], [name="' + name + '[]"]'));
  const byId = document.getElementById('ctrl_' + name);
  const el = byId || list.find(e => e.type !== 'hidden') || list[0];
  if (!el) return { found: false, reason: 'control not found' };
  const sameName = list.length ? list : [el];
  let type = (el.tagName === 'SELECT' ? (el.multiple ? 'select-multiple' : 'select') : (el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text'))).toLowerCase();
  let value = '';
  if (type === 'checkbox') value = el.checked ? '1' : '';
  else if (type === 'radio') { const r = sameName.find(e => e.checked); value = r ? r.value : ''; }
  else if (type === 'select-multiple') value = Array.from(el.selectedOptions).map(o => o.value).join(',');
  else value = el.value;
  const selector = el.id ? '#' + CSS.escape(el.id) : '[name="' + (el.getAttribute('name') || name) + '"]';
  const options = el.tagName === 'SELECT' ? Array.from(el.options).map(o => ({ value: o.value, label: (o.textContent || '').trim() })) : [];
  return { found: true, type, value, selector, options, readonly: !!(el.readOnly || el.disabled) };
}"""

LIST_JS = r"""() => {
  const out = [], seen = new Set();
  document.querySelectorAll('a[href*="act=edit"]').forEach(a => {
    let u; try { u = new URL(a.href, location.href); } catch (e) { return; }
    const id = u.searchParams.get('id'); if (!id || seen.has(id)) return;
    seen.add(id);
    const row = a.closest('[class*="tl_file"], [class*="tl_folder"], [class*="tl_content"], [class*="tl_left"], tr, li') || a;
    let label = ((row.innerText || a.getAttribute('title') || '').split('\n').map(s => s.trim()).filter(Boolean)[0]) || '';
    out.push({ id: Number(id), label: label.slice(0, 100), do: u.searchParams.get('do') || '', table: u.searchParams.get('table') || '' });
  });
  return out;
}"""

HIGHLIGHT_JS = r"""(sel) => {
  const el = document.querySelector(sel); if (!el) return false;
  el.scrollIntoView({ block: 'center', behavior: 'instant' });
  const box = el.closest('.widget, .tl_tbox, .tl_box') || el;
  box.style.outline = '3px solid #f59f00'; box.style.outlineOffset = '3px'; box.style.background = 'rgba(245,159,0,.12)';
  return true;
}"""


class ContaoError(Exception):
    """A condition the agent must not work around (missing control, unexpected page, unsupported widget)."""


def normalize(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else ""
    return "" if value is None else str(value).strip()


class BackendDriver:
    def __init__(self, page: Page, base_url: str):
        self.page = page
        self.base_url = base_url.rstrip("/")

    # ---- URLs -------------------------------------------------------------
    def _url(self, do: str, table: Optional[str], rec_id: Optional[int], edit: bool) -> str:
        params: Dict[str, Any] = {"do": do}
        if table:
            params["table"] = table
        if edit:
            params["act"] = "edit"
        if rec_id is not None:
            params["id"] = rec_id
        return f"{self.base_url}?{urlencode(params)}"

    def record_url(self, ref: RecordRef) -> str:
        return self._url(ref.do, ref.table, ref.id, edit=True)

    # ---- session ------------------------------------------------------------
    async def _on_login_screen(self) -> bool:
        try:
            return await self.page.locator('input[name="password"]').first.is_visible()
        except Exception:
            return False

    async def login(self, username: str, password: str, manual_seconds: int = 180, log=None) -> str:
        """Signs in with the entered account, or waits for the operator to sign in (SSO/MFA) in the visible window."""
        log = log or (lambda *_: None)
        await self.page.goto(self.base_url, wait_until="domcontentloaded", timeout=60000)
        await self.page.wait_for_timeout(1500)
        if not await self._on_login_screen():
            return "existing session"
        user_box = self.page.locator('input[name="username"]').first
        if username and password and await user_box.count():
            await user_box.fill(username)
            await self.page.locator('input[name="password"]').first.fill(password)
            await self.page.locator('button[type="submit"], input[type="submit"]').first.click()
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=30000)
            except Exception:
                pass
            await self.page.wait_for_timeout(1500)
            if not await self._on_login_screen():
                return "credentials"
            log("Login form is still showing - waiting for you to finish signing in (MFA/SSO) in the browser window.")
        else:
            log("Waiting for you to sign in in the browser window.")
        for _ in range(manual_seconds):
            await asyncio.sleep(1)
            try:
                if not await self._on_login_screen() and "login" not in self.page.url.lower():
                    return "manual sign-in"
            except Exception:
                continue
        raise ContaoError(f"Not signed in to {self.base_url} within {manual_seconds}s")

    # ---- navigation -------------------------------------------------------------
    async def _goto(self, url: str):
        try:
            resp = await self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            raise ContaoError(f"Could not open {url}: {str(e)[:120]}")
        if resp and resp.status >= 400:
            raise ContaoError(f"{url} returned HTTP {resp.status}")
        await self.page.wait_for_timeout(400)
        if await self._on_login_screen():
            raise ContaoError("Backend session expired (login screen shown)")

    async def open_record(self, ref: RecordRef):
        await self._goto(self.record_url(ref))
        if not await self.page.locator(FORM_SELECTOR).count():
            raise ContaoError(f"No edit form for {ref.do}/{ref.table or ''} id={ref.id} (wrong id/table, or no permission)")

    async def list_records(self, do: str, table: Optional[str], parent_id: Optional[int]) -> List[Dict[str, Any]]:
        await self._goto(self._url(do, table, parent_id, edit=False))
        return await self.page.evaluate(LIST_JS)

    # ---- fields ---------------------------------------------------------------------
    async def read_field(self, name: str) -> Dict[str, Any]:
        return await self.page.evaluate(READ_JS, name)

    async def read_values(self, names: List[str]) -> Dict[str, Dict[str, Any]]:
        return {n: await self.read_field(n) for n in names}

    async def highlight(self, name: str):
        info = await self.read_field(name)
        if info.get("found"):
            try:
                await self.page.evaluate(HIGHLIGHT_JS, info["selector"])
            except Exception:
                pass

    async def set_field(self, name: str, value: Any, widget: Optional[str] = None):
        info = await self.read_field(name)
        if not info.get("found"):
            raise ContaoError(f"Field '{name}' not found on the edit form ({info.get('reason', 'unknown')})")
        if info.get("readonly"):
            raise ContaoError(f"Field '{name}' is read-only")
        sel, ftype, text = info["selector"], info["type"], normalize(value)
        loc = self.page.locator(sel).first
        await self.highlight(name)
        if ftype == "hidden":
            if widget != "hidden":
                raise ContaoError(f"Field '{name}' is a hidden/picker widget; declare it as widget=hidden in the manifest after verifying it")
            await self.page.evaluate(
                "([s, v]) => { const e = document.querySelector(s); e.value = v; e.dispatchEvent(new Event('change', {bubbles: true})); }",
                [sel, text])
        elif widget == "hidden":
            raise ContaoError(f"Field '{name}' is a visible '{ftype}' control, not a hidden widget")
        elif ftype in ("text", "textarea", "number", "email", "url", "search", "tel"):
            await loc.fill(text, timeout=5000)
        elif ftype == "select":
            values = {o["value"] for o in info["options"]}
            if text in values:
                await loc.select_option(value=text, timeout=5000)
            else:
                labels = [o["value"] for o in info["options"] if o["label"] == text]
                if len(labels) != 1:
                    raise ContaoError(f"Option '{text}' is not available in '{name}' (options: {', '.join(sorted(v for v in values if v))[:200]})")
                await loc.select_option(value=labels[0], timeout=5000)
        elif ftype == "checkbox":
            await loc.set_checked(text not in ("", "0", "false", "False"), timeout=5000)
        elif ftype == "radio":
            await self.page.locator(f'[name="{name}"][value="{text}"]').first.check(timeout=5000)
        else:
            raise ContaoError(f"Field '{name}' has unsupported widget type '{ftype}'")

    async def save(self) -> List[str]:
        """Clicks the form's Save button. Returns Contao validation errors shown after saving (empty = none)."""
        button = self.page.locator('button[name="save"], input[name="save"], #save').first
        if not await button.count():
            raise ContaoError("Save button not found")
        await button.click(timeout=8000)
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=30000)
        except Exception:
            pass
        await self.page.wait_for_timeout(800)
        errors = await self.page.evaluate(
            "() => Array.from(document.querySelectorAll('.tl_error, .tl_gerror, p.tl_error')).map(e => (e.innerText||'').trim()).filter(Boolean)")
        return errors

    async def screenshot(self, path: str):
        """JPEG evidence with the backend header (signed-in user name) masked."""
        mask = [self.page.locator("#tmenu, #header, .tl_header, .username").first]
        try:
            await self.page.screenshot(path=path, type="jpeg", quality=60, mask=mask)
        except Exception:
            try:
                await self.page.screenshot(path=path, type="jpeg", quality=60)
            except Exception:
                pass


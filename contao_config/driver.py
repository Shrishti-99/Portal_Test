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
from urllib.parse import urlencode, urlparse

from playwright.async_api import Page

from contao_config.manifest import RecordRef
from core.auth_manager import AuthManager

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

READ_FORM_JS = r"""() => {
  const form = document.querySelector('form.tl_edit_form, form[id^="tl_"]');
  if (!form) return { found: false };
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const skip = /^(REQUEST_TOKEN|FORM_SUBMIT|FORM_FIELDS|save|saveNclose|saveNedit|saveNback|saveNcreate|saveNduplicate)$/;
  const fields = {};
  form.querySelectorAll('input, select, textarea').forEach(el => {
    const raw = el.getAttribute('name'); if (!raw) return;
    const name = raw.replace(/\[\]$/, '');
    if (skip.test(name)) return;
    let type = (el.tagName === 'SELECT' ? (el.multiple ? 'select-multiple' : 'select') : (el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text'))).toLowerCase();
    if (['submit', 'button', 'image', 'reset'].includes(type)) return;
    const isArray = raw.endsWith('[]');
    if (isArray && type !== 'select-multiple') type = 'multi';
    const labelEl = (el.id && document.querySelector('label[for="' + CSS.escape(el.id) + '"]')) ||
      (el.closest('.widget, .tl_box, div') && el.closest('.widget, .tl_box, div').querySelector('h3 label, label'));
    const legendEl = el.closest('fieldset') && el.closest('fieldset').querySelector('legend');
    let value;
    if (type === 'checkbox') value = el.checked ? '1' : '';
    else if (type === 'radio') value = el.checked ? el.value : null;
    else if (type === 'select-multiple') value = Array.from(el.selectedOptions).map(o => o.value).join(',');
    else value = el.value;
    const prev = fields[name];
    if (prev) { if (type === 'radio' && value !== null) prev.value = value; return; }
    fields[name] = {
      type, value: value === null ? '' : value, readonly: !!(el.readOnly || el.disabled),
      label: norm(labelEl ? labelEl.textContent : ''), legend: norm(legendEl ? legendEl.textContent : ''),
      options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => ({ value: o.value, label: norm(o.textContent) })) : []
    };
  });
  const legends = Array.from(form.querySelectorAll('fieldset > legend')).map(l => norm(l.textContent)).filter(Boolean);
  const btnEls = form.querySelectorAll('button[type="submit"], input[type="submit"], .tl_submit_container button, .tl_submit_container input');
  const buttons = Array.from(new Set(Array.from(btnEls).map(b => norm(b.value || b.textContent)).filter(Boolean)));
  return { found: true, fields, legends, buttons };
}"""

VERSION_JS = r"""() => {
  const m = (document.body.innerText || '').match(/Contao(?: Open Source CMS)?\s*v?(\d+\.\d+(?:\.\d+)?)/i);
  return m ? m[1] : '';
}"""

NAV_JS = r"""() => {
  const scope = Array.from(document.querySelectorAll('#left a[href*="do="], #tmenu a[href*="do="], .tl_navigation a[href*="do="], nav a[href*="do="], #navigation a[href*="do="]'));
  const anchors = scope.length ? scope : Array.from(document.querySelectorAll('a[href*="do="]'));
  const out = [], seen = new Set();
  anchors.forEach(a => {
    let u; try { u = new URL(a.href, location.href); } catch (e) { return; }
    const d = u.searchParams.get('do'); if (!d || seen.has(d)) return;
    seen.add(d);
    out.push({ do: d, label: ((a.innerText || a.getAttribute('title') || d).split('\n')[0] || d).trim().slice(0, 80) });
  });
  return out;
}"""

LOGIN_OR_BACKEND_JS = r"""() => {
  const pw = document.querySelector('input[name="password"]');
  const login = !!(pw && pw.getClientRects().length && document.querySelector('input[name="username"]'));
  const backend = !!document.querySelector('#tmenu, #left, #main, #container, body.be, .tl_navigation, form.tl_edit_form') ||
                  /contao/i.test(document.title || '');
  return { login, backend };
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


class StaleRecordError(ContaoError):
    """The record no longer holds the values the plan was made from: never overwrite, never 'restore'."""


def normalize(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else ""
    return "" if value is None else str(value).strip()


def backend_candidates(portal_url: str) -> List[str]:
    """Where the Contao backend of a portal lives:
    new portals  https://xxxx.portal.mazdaeur.com/        -> https://xxxx.portal.mazdaeur.com/contao
    old portals  https://portal.mazdaeur.com/xxxx/        -> https://portal.mazdaeur.com/xxxx/contao
    The site root (https://portal.mazdaeur.com/contao) is a different Contao and is never used for a market portal."""
    parsed = urlparse(portal_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    segments = [s for s in parsed.path.split("/") if s]
    if segments and segments[-1].lower() == "contao":   # a backend address was typed in
        segments = segments[:-1]
    out = [f"{origin}/{segments[0]}/contao" if segments else f"{origin}/contao"]
    if len(segments) > 1:
        out.append(f"{origin}/{'/'.join(segments)}/contao")
    return out


class BackendDriver:
    def __init__(self, page: Page, base_url: str = "", interactive: bool = False):
        self.page = page
        self.base_url = base_url.rstrip("/")
        self.interactive = interactive   # a person can see the window (needed to complete an MFA prompt)
        self._credentials: Optional[tuple] = None
        self._manual_seconds = 180
        self._relogins = 0

    # ---- URLs -------------------------------------------------------------
    def _url(self, do: str, table: Optional[str], rec_id: Optional[int], edit: bool, expand: bool = False) -> str:
        params: Dict[str, Any] = {"do": do}
        if table:
            params["table"] = table
        if edit:
            params["act"] = "edit"
        if rec_id is not None:
            params["id"] = rec_id
        if expand:
            params["ptg"] = "all"   # Contao: expand the whole tree
        return f"{self.base_url}?{urlencode(params)}"

    def record_url(self, ref: RecordRef) -> str:
        return self._url(ref.do, ref.table, ref.id, edit=True)

    async def detect_backend(self, portal_url: str) -> str:
        """Finds the Contao backend URL of a portal (see backend_candidates). The backend normally sits behind the Mazda SSO,
        so a redirect to another host (the SSO sign-in) counts as 'found'; the sign-in then confirms it really is Contao."""
        tried = []
        for url in backend_candidates(portal_url):
            try:
                resp = await self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
                await self.page.wait_for_timeout(800)
                state = await self.page.evaluate(LOGIN_OR_BACKEND_JS)
                redirected = urlparse(self.page.url).hostname != urlparse(url).hostname
            except Exception as e:
                tried.append(f"{url} ({str(e)[:60]})")
                continue
            if resp and resp.status < 400 and (state["login"] or state["backend"] or redirected):
                return url
            tried.append(f"{url} (HTTP {resp.status if resp else '?'}, no Contao login)")
        raise ContaoError("Contao backend not found for " + portal_url + ". Tried: " + "; ".join(tried)
                          + ". Enter the backend URL under Advanced settings.")

    # ---- session ------------------------------------------------------------
    async def _on_login_screen(self) -> bool:
        try:
            return await self.page.locator('input[name="password"]').first.is_visible()
        except Exception:
            return False

    async def _confirm_backend(self, how: str) -> str:
        """After signing in the Contao backend must really be on screen (not the portal home page or an error page)."""
        state = {"backend": False}
        for _ in range(3):
            try:
                state = await self.page.evaluate(LOGIN_OR_BACKEND_JS)
            except Exception:
                state = {"backend": False}
            if state["backend"]:
                return how
            await self.page.wait_for_timeout(1500)
        title = ""
        try:
            title = (await self.page.title())[:60]
        except Exception:
            pass
        raise ContaoError(f"Signed in, but no Contao backend opened at {self.base_url} (the browser is at {self.page.url[:100]}, "
                          f"page title '{title}'). Check the backend URL, or that this account may open the Contao backend.")

    async def login(self, username: str, password: str, manual_seconds: int = 180, log=None) -> str:
        """Signs in to the backend: first the Mazda SSO (when the backend redirects there), then the Contao form if one is shown.
        Without credentials it waits for the operator to sign in in the visible window."""
        log = log or (lambda *_: None)
        self._credentials, self._manual_seconds = (username, password) if username and password else None, manual_seconds   # memory only
        sso = False
        if username and password:
            auth = AuthManager(username, password, interactive=self.interactive, log=lambda m: log(m), allow_target_login_form=True)
            res = await auth.authenticate(self.page, self.base_url)
            if not res["authenticated"]:
                raise ContaoError(f"Sign-in to {self.base_url} failed: {res.get('error') or 'unknown error'}")
            sso = res["auth_method"] != "Active SSO Session"
            if sso:
                log(f"Signed in through {res['auth_method']}.")
        await self.page.goto(self.base_url, wait_until="domcontentloaded", timeout=60000)
        await self.page.wait_for_timeout(1500)
        if not await self._on_login_screen():
            return await self._confirm_backend("SSO" if sso else "existing session")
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
                return await self._confirm_backend("SSO + Contao form" if sso else "credentials")
            log("Login form is still showing - waiting for you to finish signing in (MFA/SSO) in the browser window.")
        else:
            log("Waiting for you to sign in in the browser window.")
        for _ in range(manual_seconds):
            await asyncio.sleep(1)
            try:
                if not await self._on_login_screen() and "login" not in self.page.url.lower():
                    return await self._confirm_backend("manual sign-in")
            except ContaoError:
                raise
            except Exception:
                continue
        raise ContaoError(f"Not signed in to {self.base_url} within {manual_seconds}s")

    # ---- navigation -------------------------------------------------------------
    async def _goto(self, url: str):
        """Opens a backend URL. Retries transient failures (timeouts, 5xx) and re-signs-in once if the session expired."""
        last = f"Could not open {url}"
        for attempt in range(3):
            try:
                resp = await self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception as e:
                last = f"Could not open {url}: {str(e)[:120]}"
                await asyncio.sleep(1 + attempt)
                continue
            if resp and resp.status >= 500:
                last = f"{url} returned HTTP {resp.status}"
                await asyncio.sleep(1 + attempt)
                continue
            if resp and resp.status >= 400:
                raise ContaoError(f"{url} returned HTTP {resp.status}")
            await self.page.wait_for_timeout(400)
            if await self._on_login_screen():
                if self._relogins >= 2 or not self._credentials:
                    raise ContaoError("Backend session expired (login screen shown)")
                self._relogins += 1
                await self.login(*self._credentials, manual_seconds=self._manual_seconds)
                continue
            return
        raise ContaoError(last)

    async def open_record(self, ref: RecordRef):
        await self._goto(self.record_url(ref))
        if not await self.page.locator(FORM_SELECTOR).count():
            raise ContaoError(f"No edit form for {ref.do}/{ref.table or ''} id={ref.id} (wrong id/table, or no permission)")

    async def list_records(self, do: str, table: Optional[str], parent_id: Optional[int], expand: bool = False) -> List[Dict[str, Any]]:
        await self._goto(self._url(do, table, parent_id, edit=False, expand=expand or do == "page"))
        return await self.page.evaluate(LIST_JS)

    async def read_form(self) -> Dict[str, Any]:
        """Every control of the open edit form: {fields: {name: {type, value, options, label, legend, readonly}}, legends, buttons}."""
        form = await self.page.evaluate(READ_FORM_JS)
        if not form.get("found"):
            raise ContaoError("No edit form is open")
        return form

    async def version(self) -> str:
        """Contao version shown on the backend landing page ('' if not shown)."""
        await self._goto(self.base_url)
        return await self.page.evaluate(VERSION_JS)

    async def list_nav(self) -> List[Dict[str, Any]]:
        """Backend modules shown in the navigation (landing page)."""
        await self._goto(self.base_url)
        return await self.page.evaluate(NAV_JS)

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
        statuses: List[int] = []

        def on_response(resp):
            if resp.request.method == "POST" and resp.request.is_navigation_request():
                statuses.append(resp.status)

        self.page.on("response", on_response)
        try:
            await button.click(timeout=8000)
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=30000)
            except Exception:
                pass
            await self.page.wait_for_timeout(800)
        finally:
            self.page.remove_listener("response", on_response)
        errors = await self.page.evaluate(
            "() => Array.from(document.querySelectorAll('.tl_error, .tl_gerror, p.tl_error')).map(e => (e.innerText||'').trim()).filter(Boolean)")
        errors += [f"Save request returned HTTP {s}" for s in statuses if s >= 400]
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


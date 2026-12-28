"""
Enterprise Authentication Manager
Handles SSO (Auth0, Microsoft Entra ID, SAML, OAuth 2.0/OIDC) for Playwright pages.
- Waits for real conditions (login form / target host) instead of fixed sleeps
- Reports wrong-credential errors explicitly
- Detects MFA challenges: waits for the user in a visible browser, fails with a clear message when headless
- Guards against ExecutionContextDestroyed during redirects
"""

import asyncio
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

from playwright.async_api import Page

from core.stability import wait_for_stable

PASSWORD_SELECTORS = ['input[type="password"]', 'input[name="password"]', 'input#password', 'input[name="passwd"]']
USER_SELECTORS = ['input[name="username"]', 'input#username', 'input[type="email"]', 'input[name="loginfmt"]', 'input[type="text"]']
SUBMIT_SELECTORS = ['button:has-text("LOGIN")', 'button:has-text("Log in")', 'button:has-text("Sign in")', 'button[type="submit"]', 'input[type="submit"]']
NEXT_SELECTORS = 'button:has-text("Next"), input[value="Next"], button#idSIButton9'
MFA_SELECTORS = ('input[autocomplete="one-time-code"], input[name="code"], input#code, input[name="otp"], '
                 'input[name*="verification" i], input[name*="mfa" i]')
ERROR_SELECTORS = '.alert, .error, .error-message, #error-message, [role="alert"], .ulp-input-error-message'


class AuthManager:
    def __init__(self, username: str, password: str, mfa_timeout_seconds: int = 60,
                 interactive: bool = False, log: Optional[Callable[[str], None]] = None,
                 allow_target_login_form: bool = False):
        self.username = username
        self.password = password
        self.mfa_timeout_seconds = mfa_timeout_seconds
        self.interactive = interactive  # True when a human can see the browser window
        # True when the target site shows its own login form after SSO (e.g. the Contao backend): being back on the
        # target host is then enough, the caller signs in to that form itself.
        self.allow_target_login_form = allow_target_login_form
        self._log = log or (lambda m: None)

    # ---------- helpers ----------
    @staticmethod
    async def _first_visible(page: Page, selectors):
        for sel in selectors:
            loc = page.locator(sel).first
            try:
                if await loc.count() > 0 and await loc.is_visible():
                    return loc
            except Exception:
                continue
        return None

    async def _login_form_visible(self, page: Page) -> bool:
        return await self._first_visible(page, PASSWORD_SELECTORS) is not None

    async def _on_target(self, page: Page, target_host: str) -> bool:
        try:
            if urlparse(page.url).hostname != target_host:
                return False
            return self.allow_target_login_form or not await self._login_form_visible(page)
        except Exception:
            return False

    async def _goto(self, page: Page, url: str) -> Optional[str]:
        last = None
        for attempt in (1, 2):
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=60000)
                return None
            except Exception as e:
                last = str(e)
                self._log(f"Could not reach {url} (attempt {attempt}/2): {last[:120]}")
        return last

    # ---------- main flow ----------
    async def authenticate(self, page: Page, target_portal_url: str) -> Dict[str, Any]:
        target_host = urlparse(target_portal_url).hostname
        result = {"portal_url": target_portal_url, "target_host": target_host, "authenticated": False,
                  "auth_method": "Unknown", "error": None}

        err = await self._goto(page, target_portal_url)
        if err:
            result["error"] = f"Could not reach {target_portal_url}: {err}"
            return result
        await wait_for_stable(page, 8000)

        if await self._on_target(page, target_host):
            result["authenticated"] = True
            result["auth_method"] = "Active SSO Session"
            return result

        current = page.url
        if "sso.capps.mazdaeur.com" in current:
            result["auth_method"] = "Mazda Central Auth0 SSO"
        elif "login.microsoftonline.com" in current:
            result["auth_method"] = "Microsoft Entra ID"
        else:
            result["auth_method"] = "Enterprise SSO"

        try:
            user_input = await self._first_visible(page, USER_SELECTORS)
            if user_input:
                await user_input.fill(self.username)

            pass_input = await self._first_visible(page, PASSWORD_SELECTORS)
            if not pass_input:  # two-step flow (e.g. Entra ID): submit username first, then wait for the password field
                nxt = page.locator(NEXT_SELECTORS).first
                if await nxt.count() > 0 and await nxt.is_visible():
                    await nxt.click()
                try:
                    await page.locator(", ".join(PASSWORD_SELECTORS)).first.wait_for(state="visible", timeout=10000)
                except Exception:
                    pass
                pass_input = await self._first_visible(page, PASSWORD_SELECTORS)
            if not pass_input:
                result["error"] = "SSO login form not recognised (no password field found)."
                return result

            await pass_input.fill(self.password)
            submit = await self._first_visible(page, SUBMIT_SELECTORS)
            if submit:
                await submit.click()
            else:
                await page.keyboard.press("Enter")

            return await self._wait_for_login(page, target_host, result)
        except Exception as e:
            if await self._on_target(page, target_host):
                result["authenticated"] = True
            else:
                result["error"] = f"Authentication error: {str(e)[:200]}"
            return result

    async def _wait_for_login(self, page: Page, target_host: str, result: Dict[str, Any]) -> Dict[str, Any]:
        timeout = max(self.mfa_timeout_seconds, 180 if self.interactive else 0)
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        mfa_announced = False
        while loop.time() < deadline:
            if await self._on_target(page, target_host):
                await wait_for_stable(page, 8000)
                result["authenticated"] = True
                return result
            try:
                err_loc = page.locator(ERROR_SELECTORS).first
                if await err_loc.count() > 0 and await err_loc.is_visible():
                    msg = (await err_loc.inner_text()).strip()
                    if msg:
                        result["error"] = f"SSO authentication error: {msg[:200]}"
                        return result
                mfa = page.locator(MFA_SELECTORS).first
                if await mfa.count() > 0 and await mfa.is_visible():
                    if not self.interactive:
                        result["error"] = ("MFA challenge detected. Re-run with the visible (foreground) browser "
                                           "so you can complete it, or use an account without MFA.")
                        return result
                    if not mfa_announced:
                        self._log("MFA required: complete the verification in the open browser window.")
                        mfa_announced = True
            except Exception:
                pass  # redirect in progress
            await asyncio.sleep(0.5)
        result["error"] = f"Authentication redirect timeout after {timeout}s (still on {urlparse(page.url).hostname})."
        return result

    async def verify_session_active(self, page: Page, portal_url: str) -> bool:
        try:
            resp = await page.goto(portal_url, wait_until="domcontentloaded", timeout=20000)
            if not resp or resp.status in (401, 403):
                return False
            return await self._on_target(page, urlparse(portal_url).hostname)
        except Exception:
            return False

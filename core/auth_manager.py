"""
Enterprise Authentication Manager
Handles SSO (Auth0, Microsoft Entra ID, SAML, OAuth 2.0/OIDC),
session validation, domain-bound verification, and manual MFA support.
Guards against ExecutionContextDestroyed during redirects.
"""

import asyncio
from typing import Dict, Any, Optional
from urllib.parse import urlparse
from playwright.async_api import Page


class AuthManager:
    def __init__(self, username: str, password: str, mfa_timeout_seconds: int = 60):
        self.username = username
        self.password = password
        self.mfa_timeout_seconds = mfa_timeout_seconds

    async def authenticate(self, page: Page, target_portal_url: str) -> Dict[str, Any]:
        """
        Navigates to target portal and authenticates through SSO.
        Safely awaits navigation redirect back to the target host.
        """
        result = {
            "portal_url": target_portal_url,
            "target_host": urlparse(target_portal_url).hostname,
            "authenticated": False,
            "auth_method": "Unknown",
            "error": None
        }

        target_host = urlparse(target_portal_url).hostname

        try:
            await page.goto(target_portal_url, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(3000)
        except Exception as e:
            result["error"] = f"Could not reach {target_portal_url}: {str(e)}"
            return result

        current_url = page.url

        # Check if already authenticated (target host reached without SSO redirect)
        if urlparse(current_url).hostname == target_host and "login" not in current_url.lower():
            result["authenticated"] = True
            result["auth_method"] = "Active SSO Session"
            return result

        # Identify SSO provider
        if "sso.capps.mazdaeur.com" in current_url:
            result["auth_method"] = "Mazda Central Auth0 SSO"
        elif "login.microsoftonline.com" in current_url:
            result["auth_method"] = "Microsoft Entra ID"
        else:
            result["auth_method"] = "Enterprise SSO"

        try:
            # Locate username input
            user_selectors = [
                'input[name="username"]', 'input#username', 'input[type="email"]',
                'input[name="loginfmt"]', 'input[type="text"]'
            ]
            user_input = None
            for sel in user_selectors:
                loc = page.locator(sel).first
                try:
                    if await loc.count() > 0 and await loc.is_visible():
                        user_input = loc
                        break
                except Exception:
                    continue

            if user_input:
                await user_input.fill(self.username)
                await page.keyboard.press("Tab")

            # Check for multi-step 'Next' button (e.g. Microsoft Entra)
            try:
                next_btn = page.locator('button:has-text("Next"), input[value="Next"], button#idSIButton9').first
                if await next_btn.count() > 0 and await next_btn.is_visible():
                    await next_btn.click()
                    await page.wait_for_timeout(2000)
            except Exception:
                pass

            # Locate password input
            pass_selectors = [
                'input[name="password"]', 'input#password', 'input[type="password"]',
                'input[name="passwd"]'
            ]
            pass_input = None
            for sel in pass_selectors:
                loc = page.locator(sel).first
                try:
                    if await loc.count() > 0 and await loc.is_visible():
                        pass_input = loc
                        break
                except Exception:
                    continue

            if pass_input:
                await pass_input.fill(self.password)

            # Click Submit / Login
            submit_selectors = [
                'button:has-text("LOGIN")', 'button:has-text("Sign in")',
                'button[type="submit"]', 'input[type="submit"]'
            ]
            submit_btn = None
            for sel in submit_selectors:
                loc = page.locator(sel).first
                try:
                    if await loc.count() > 0 and await loc.is_visible():
                        submit_btn = loc
                        break
                except Exception:
                    continue

            if submit_btn:
                await submit_btn.click()

            # Wait directly for navigation redirect back to target portal host
            # Do NOT run DOM queries here while redirect is destroying execution context
            await page.wait_for_url(
                lambda u: urlparse(u).hostname == target_host,
                timeout=self.mfa_timeout_seconds * 1000
            )
            await page.wait_for_load_state("domcontentloaded")
            await page.wait_for_timeout(2500)
            result["authenticated"] = True

        except Exception as e:
            # Check if navigation actually completed despite timeout
            if urlparse(page.url).hostname == target_host:
                result["authenticated"] = True
            else:
                try:
                    err_loc = page.locator('.alert, .error, .error-message, #error-message').first
                    if await err_loc.count() > 0 and await err_loc.is_visible():
                        msg = await err_loc.inner_text()
                        result["error"] = f"SSO Authentication error: {msg.strip()}"
                    else:
                        result["error"] = f"Authentication redirect timeout or error: {str(e)}"
                except Exception:
                    result["error"] = f"Authentication error: {str(e)}"

        return result

    async def verify_session_active(self, page: Page, portal_url: str) -> bool:
        try:
            resp = await page.goto(portal_url, wait_until="domcontentloaded", timeout=20000)
            if not resp or resp.status in [401, 403]:
                return False
            if "login" in page.url.lower() or "sso" in page.url.lower():
                return False
            return True
        except Exception:
            return False

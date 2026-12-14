"""
Enterprise Authentication Manager
Handles SSO (Auth0, Microsoft Entra ID, SAML, OAuth 2.0/OIDC),
session validation, domain-bound verification, and manual MFA support.
"""

import asyncio
from typing import Dict, Any, Optional
from urllib.parse import urlparse
from playwright.async_api import Page, BrowserContext


class AuthManager:
    def __init__(self, username: str, password: str, mfa_timeout_seconds: int = 120):
        self.username = username
        self.password = password
        self.mfa_timeout_seconds = mfa_timeout_seconds

    async def authenticate(self, page: Page, target_portal_url: str) -> Dict[str, Any]:
        """
        Navigates to target portal and authenticates through SSO.
        Supports automatic credential injection and interactive MFA completion.
        """
        result = {
            "portal_url": target_portal_url,
            "target_host": urlparse(target_portal_url).hostname,
            "authenticated": False,
            "auth_method": "Unknown",
            "requires_mfa": False,
            "error": None
        }

        target_host = urlparse(target_portal_url).hostname
        await page.goto(target_portal_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(3000)

        current_url = page.url

        # Detect SSO Provider
        if "sso.capps.mazdaeur.com" in current_url:
            result["auth_method"] = "Mazda Central Auth0 SSO"
        elif "login.microsoftonline.com" in current_url:
            result["auth_method"] = "Microsoft Entra ID"
        elif "saml" in current_url.lower():
            result["auth_method"] = "SAML Identity Provider"
        elif "login" in current_url.lower():
            result["auth_method"] = "Form-Based Login"
        else:
            # Already authenticated via active session
            result["authenticated"] = True
            result["auth_method"] = "Session Cookie / SSO Token"
            return result

        try:
            # Locate username input across common enterprise SSO selectors
            user_selectors = [
                'input[name="username"]', 'input#username', 'input[type="email"]',
                'input[name="loginfmt"]', 'input#cred_userid_inputtext', 'input[type="text"]'
            ]
            user_input = None
            for sel in user_selectors:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    user_input = loc
                    break

            if user_input:
                await user_input.fill(self.username)
                await page.keyboard.press("Tab")

            # Check if next button is required (e.g. Entra ID / Microsoft login)
            next_btn = page.locator('button:has-text("Next"), input[value="Next"], button#idSIButton9').first
            if await next_btn.count() > 0 and await next_btn.is_visible():
                await next_btn.click()
                await page.wait_for_timeout(2000)

            # Locate password input
            pass_selectors = [
                'input[name="password"]', 'input#password', 'input[type="password"]',
                'input[name="passwd"]', 'input#cred_password_inputtext'
            ]
            pass_input = None
            for sel in pass_selectors:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    pass_input = loc
                    break

            if pass_input:
                await pass_input.fill(self.password)

            # Locate Submit / Login button
            submit_btn = page.locator(
                'button:has-text("LOGIN"), button:has-text("Sign in"), button[type="submit"], input[type="submit"]'
            ).first
            if await submit_btn.count() > 0 and await submit_btn.is_visible():
                await submit_btn.click()

            # Check for MFA / Push Notification challenge
            await page.wait_for_timeout(3000)
            mfa_indicator = await page.query_selector(
                '[id*="mfa"], [class*="mfa"], [id*="proof"], [class*="challenge"], text="Approve", text="verification code"'
            )
            if mfa_indicator:
                result["requires_mfa"] = True
                print(f"[AUTH] MFA challenge detected on {current_url}. Awaiting manual user completion...")

            # Wait until returned to the target portal domain
            await page.wait_for_url(
                lambda u: urlparse(u).hostname == target_host,
                timeout=self.mfa_timeout_seconds * 1000 if result["requires_mfa"] else 45000
            )
            await page.wait_for_load_state("domcontentloaded")
            await page.wait_for_timeout(2000)
            result["authenticated"] = True

        except Exception as e:
            # Extract error message from page if available
            err_el = await page.query_selector('.alert, .error, .error-message, #error-message, .form-error')
            msg = await err_el.inner_text() if err_el else str(e)
            result["error"] = f"SSO Authentication failed: {msg.strip()}"

        return result

    async def verify_session_active(self, page: Page, portal_url: str) -> bool:
        """Verifies if the session is active or has expired."""
        try:
            resp = await page.goto(portal_url, wait_until="domcontentloaded", timeout=20000)
            if not resp or resp.status in [401, 403]:
                return False
            # If redirected back to login page, session has expired
            if "login" in page.url.lower() or "sso" in page.url.lower():
                return False
            return True
        except Exception:
            return False

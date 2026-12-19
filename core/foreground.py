"""
Foreground (watch-it-live) helpers.
When the browser runs visibly, every page gets a small non-interactive banner telling the viewer which portal
(OLD baseline / NEW candidate) it is and what the agent is doing right now. The banner is a custom element with a
shadow root, so it never matches the selectors or text walkers the comparison engines use.
"""

import json
from typing import Optional

from playwright.async_api import BrowserContext, Page

BANNER_TAG = "qa-agent-banner"

_INIT = r"""
(() => {
  if (window.top !== window) return;
  const label = %LABEL%, color = %COLOR%;
  const render = () => {
    let host = document.querySelector('%TAG%');
    if (!host) {
      host = document.createElement('%TAG%');
      host.style.cssText = 'position:fixed;z-index:2147483647;left:10px;bottom:10px;pointer-events:none;';
      host.attachShadow({mode: 'open'});
      (document.documentElement || document).appendChild(host);
    }
    let step = '';
    try { step = sessionStorage.getItem('__qaStep') || ''; } catch (e) {}
    host.shadowRoot.innerHTML =
      '<div style="font:600 12px/1.4 -apple-system,Segoe UI,sans-serif;color:#fff;background:' + color +
      ';padding:6px 10px;border-radius:6px;box-shadow:0 2px 8px rgba(0,0,0,.35);max-width:520px;opacity:.95">' +
      '\u25CF QA AGENT \u2022 ' + label + (step ? '<div style="font-weight:400;opacity:.9">' + step.replace(/</g, '&lt;') + '</div>' : '') + '</div>';
  };
  window.__qaRender = render;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', render); else render();
})();
"""


async def install_banner(context: BrowserContext, label: str, color: str):
    script = (_INIT.replace("%LABEL%", json.dumps(label)).replace("%COLOR%", json.dumps(color)).replace("%TAG%", BANNER_TAG))
    await context.add_init_script(script)


async def announce(page: Optional[Page], text: str, front: bool = False):
    """Updates the on-page banner (and optionally raises the window). Never raises."""
    if page is None:
        return
    try:
        if front:
            await page.bring_to_front()
        await page.evaluate(
            "t => { try { sessionStorage.setItem('__qaStep', t); } catch (e) {} if (window.__qaRender) window.__qaRender(); }",
            text[:140])
    except Exception:
        pass


async def banner_visible(page: Page, visible: bool):
    try:
        await page.evaluate(
            "(v) => { const h = document.querySelector('%s'); if (h) h.style.display = v ? '' : 'none'; }" % BANNER_TAG, visible)
    except Exception:
        pass

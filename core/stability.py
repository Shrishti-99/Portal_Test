"""Waits for a page to actually settle instead of sleeping for fixed times (a major source of flaky findings)."""

import asyncio
from playwright.async_api import Page

_SIGNATURE_JS = """() => {
  const b = document.body;
  return b ? (b.innerText.length + ':' + document.querySelectorAll('*').length + ':' + document.readyState) : 'no-body';
}"""


async def wait_for_stable(page: Page, timeout_ms: int = 9000, samples: int = 3, interval_ms: int = 250):
    """Returns once network is idle (best effort) and the DOM signature is unchanged for `samples` polls."""
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout_ms / 1000
    try:
        await page.wait_for_load_state("networkidle", timeout=min(4000, timeout_ms))
    except Exception:
        pass
    last, same = None, 0
    while loop.time() < deadline:
        try:
            sig = await page.evaluate(_SIGNATURE_JS)
        except Exception:
            sig = None  # context destroyed by a redirect: keep polling
        if sig is not None and sig == last and not sig.endswith(":loading"):
            same += 1
            if same >= samples:
                return True
        else:
            same = 0
        last = sig
        await asyncio.sleep(interval_ms / 1000)
    return False

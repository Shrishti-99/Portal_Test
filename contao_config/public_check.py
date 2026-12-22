"""
Public-side verification after a configuration run: compares what a visitor of the OLD and NEW portal sees.

Checked on the portal home pages (signed in through the portal's normal sign-in):
  * social network links present on the old portal are present on the new one
  * footer links of the old portal exist in the new footer
  * internal links of the new portal load (no HTTP error) and carry the expected `.html` suffix, never `.html.html`
Read-only: only GET requests, nothing is submitted.
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

from core.auth_manager import AuthManager

SOCIAL_HOSTS = ("facebook.com", "twitter.com", "x.com", "instagram.com", "youtube.com", "linkedin.com", "plus.google.com")
SAMPLE_LINKS = 8
FILE_EXT = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|zip|csv|png|jpe?g|gif|svg|ico|css|js)$", re.IGNORECASE)

LINKS_JS = r"""() => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const region = a => a.closest('footer, #footer, .footer') ? 'footer' : (a.closest('header, #header, .header, nav, .navbar') ? 'header' : 'content');
  return { title: document.title, links: Array.from(document.querySelectorAll('a[href]')).map(a => ({
    href: a.href, text: norm(a.innerText || a.getAttribute('aria-label') || a.getAttribute('title') || ''), region: region(a) })) };
}"""


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def social_hosts(links: List[Dict[str, Any]]) -> List[str]:
    return sorted({h for l in links for h in SOCIAL_HOSTS if _host(l["href"]) == h or _host(l["href"]).endswith("." + h)})


def footer_texts(links: List[Dict[str, Any]]) -> List[str]:
    texts = {l["text"].strip() for l in links if l["region"] == "footer" and re.sub(r"[^a-z0-9]+", "", l["text"].lower())}
    return sorted(texts)


def internal_links(links: List[Dict[str, Any]], base_url: str) -> List[str]:
    """Distinct same-host page links (no anchors, mail/tel, files), in page order."""
    host, seen, out = _host(base_url), set(), []
    for l in links:
        u = urlparse(l["href"])
        if u.scheme not in ("http", "https") or _host(l["href"]) != host or FILE_EXT.search(u.path) or "logout" in u.path.lower():
            continue
        key = u.path.rstrip("/") or "/"
        if key == "/" or key in seen:
            continue
        seen.add(key)
        out.append(l["href"].split("#")[0])
    return out


def suffix_problems(urls: List[str], expect_suffix: str = ".html") -> Dict[str, List[str]]:
    doubled = [u for u in urls if urlparse(u).path.endswith(expect_suffix + expect_suffix)]
    missing = [u for u in urls if not urlparse(u).path.endswith(expect_suffix) and "." not in urlparse(u).path.rsplit("/", 1)[-1]]
    return {"doubled": doubled, "missing": missing}


def compare_public(old: Dict[str, Any], new: Dict[str, Any], statuses: Dict[str, int], base_new: str) -> Dict[str, Any]:
    old_social, new_social = social_hosts(old["links"]), social_hosts(new["links"])
    old_footer, new_footer = footer_texts(old["links"]), footer_texts(new["links"])
    missing_social = [h for h in old_social if h not in new_social]
    missing_footer = [t for t in old_footer if re.sub(r"[^a-z0-9]+", "", t.lower()) not in {re.sub(r"[^a-z0-9]+", "", x.lower()) for x in new_footer}]
    urls = list(statuses)
    broken = [f"{u} (HTTP {s})" for u, s in statuses.items() if s >= 400 or s == 0]
    sfx = suffix_problems(urls)
    rows = [
        {"module": "Social network links", "old": len(old_social), "new": len(new_social), "status": "REVIEW" if missing_social else "ALREADY_OK",
         "note": ("missing in new: " + ", ".join(missing_social)) if missing_social else ""},
        {"module": "Footer links", "old": len(old_footer), "new": len(new_footer), "status": "REVIEW" if missing_footer else "ALREADY_OK",
         "note": ("missing in new: " + ", ".join(missing_footer[:6])) if missing_footer else ""},
        {"module": "Internal links that load", "old": "", "new": f"{len(urls) - len(broken)}/{len(urls)}", "status": "REVIEW" if broken else "ALREADY_OK",
         "note": "; ".join(broken[:4])},
        {"module": "'.html' URL suffix", "old": "", "new": f"{len(urls) - len(sfx['missing']) - len(sfx['doubled'])}/{len(urls)}",
         "status": "REVIEW" if (sfx["missing"] or sfx["doubled"]) else "ALREADY_OK",
         "note": ("doubled suffix: " + ", ".join(sfx["doubled"][:3]) if sfx["doubled"] else "") +
                 ("no suffix: " + ", ".join(sfx["missing"][:3]) if sfx["missing"] else "")},
    ]
    bad = [r for r in rows if r["status"] != "ALREADY_OK"]
    return {"status": "REVIEW" if bad else "ALREADY_OK",
            "message": ("Public pages differ from the old portal: " + "; ".join(f"{r['module']} ({r['note']})" for r in bad)[:300]) if bad
            else f"Social links, footer links and {len(urls)} sampled internal link(s) of the new portal match the old portal.",
            "details": {"rows": rows, "missing_social": missing_social, "missing_footer": missing_footer}}


async def _collect(page) -> Dict[str, Any]:
    await page.wait_for_load_state("domcontentloaded")
    await page.wait_for_timeout(800)
    return await page.evaluate(LINKS_JS)


async def run_public_check(browser, sync) -> Dict[str, Any]:
    """Signs in to both public portals, compares the home pages and samples the new portal's internal links."""
    sides: Dict[str, Dict[str, Any]] = {}
    contexts = []
    try:
        for side, url in (("old", sync.old_portal_url), ("new", sync.new_portal_url)):
            ctx = await browser.new_context(viewport={"width": 1400, "height": 900}, ignore_https_errors=sync.settings.ignore_tls_errors)
            contexts.append(ctx)
            page = await ctx.new_page()
            auth = await AuthManager(sync._username, sync._password).authenticate(page, url)
            if not auth.get("authenticated"):
                return {"status": "REVIEW", "details": {},
                        "message": f"NOT TESTED: could not sign in to the {side} public portal ({auth.get('error') or 'sign-in failed'}). "
                                   "The public-side check uses the same account as the portal sign-in; check it manually."}
            data = await _collect(page)
            sides[side] = {"page": page, **data}
            name = f"public-check_{side}.jpg"
            folder = sync.run_path / "evidence"
            folder.mkdir(parents=True, exist_ok=True)
            try:
                await page.screenshot(path=str(folder / name), type="jpeg", quality=60)
                sync._evidence.setdefault("public-check", {})[side] = name
            except Exception:
                pass
        new_page = sides["new"]["page"]
        statuses: Dict[str, int] = {}
        for url in internal_links(sides["new"]["links"], sync.new_portal_url)[:SAMPLE_LINKS]:
            try:
                resp = await new_page.request.get(url, timeout=20000)
                statuses[url] = resp.status
            except Exception:
                statuses[url] = 0
        return compare_public(sides["old"], sides["new"], statuses, sync.new_portal_url)
    finally:
        for ctx in contexts:
            await ctx.close()

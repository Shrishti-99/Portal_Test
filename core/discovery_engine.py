"""
Recursive Portal Discovery Engine
Systematically discovers all accessible pages, menus, submenus, forms,
buttons, hyperlinks, and documents using depth-controlled recursive crawling.
Maintains an authoritative discovery manifest.
"""

import asyncio
import re
from typing import Callable, Dict, List, Set, Any, Optional
from urllib.parse import urlparse, urljoin, urldefrag
from playwright.async_api import Page, BrowserContext

from core.stability import wait_for_stable


class DiscoveryEngine:
    def __init__(
        self,
        base_url: str,
        max_depth: int = 3,
        max_pages: int = 40,
        page_timeout_ms: int = 30000,
        only_paths: Optional[List[str]] = None,
        on_page: Optional[Callable[[int, int, str], None]] = None,
        label: str = ""
    ):
        self.base_url = base_url.rstrip("/") + "/"
        self.parsed_base = urlparse(self.base_url)
        self.max_depth = max_depth
        self.max_pages = max_pages
        self.page_timeout_ms = page_timeout_ms
        self.only_paths = only_paths  # TARGETED mode: crawl exactly these pages, no link following
        self.on_page = on_page
        self.label = label
        self.truncated = False

        self.visited_urls: Set[str] = set()
        self.manifest: List[Dict[str, Any]] = []
        self.discovered_documents: List[Dict[str, Any]] = []
        self.discovered_external_links: List[Dict[str, Any]] = []

    def _normalize_url(self, raw_url: str) -> Optional[str]:
        if not raw_url:
            return None
        # Remove fragment
        clean_url, _ = urldefrag(raw_url)
        parsed = urlparse(clean_url)

        # Ignore javascript:, mailto:, tel:
        if parsed.scheme in ["javascript", "mailto", "tel"]:
            return None

        # Resolve relative URLs
        if not parsed.scheme or not parsed.netloc:
            clean_url = urljoin(self.base_url, clean_url)
            parsed = urlparse(clean_url)

        # Enforce same-origin / same portal host
        if parsed.hostname != self.parsed_base.hostname:
            return None

        # Never follow logout links: they would end the session mid-run and make every later page look broken.
        if re.search(r"log-?out|sign-?out", parsed.path, re.IGNORECASE):
            return None

        # Stay inside the portal's own path (e.g. /mme/), not sibling apps on the same host such as /explorer.
        base_path = self.parsed_base.path.rstrip("/")
        if base_path and not (parsed.path.rstrip("/") == base_path or parsed.path.startswith(base_path + "/")):
            return None

        # Query-string variants (?view=list, ?redirect=...) are views of the same page, not separate pages.
        clean_url = parsed._replace(query="").geturl()
        return clean_url.rstrip("/") or "/"

    async def _expand_interactive_menus(self, page: Page):
        """Expands collapsible navbars, dropdowns, and mega-menus to discover hidden links."""
        try:
            await page.evaluate('''() => {
                // Click dropdown toggles
                const toggles = document.querySelectorAll('[data-bs-toggle="dropdown"], .dropdown-toggle, nav .submenu > a');
                toggles.forEach(t => {
                    try { t.dispatchEvent(new MouseEvent('mouseover', { bubbles: true })); } catch(e){}
                });
            }''')
            await page.wait_for_timeout(500)
        except Exception:
            pass

    async def inspect_single_page(self, page: Page, current_url: str, current_depth: int) -> Dict[str, Any]:
        """Deeply inspects a single page and extracts elements, links, and documents."""
        page_entry = {
            "url": current_url,
            "depth": current_depth,
            "title": "",
            "headings": [],
            "internal_links": [],
            "external_links": [],
            "documents": [],
            "interactive_elements": {
                "buttons": 0,
                "forms": 0,
                "inputs": 0,
                "dropdowns": 0,
                "tables": 0
            },
            "status": 200,
            "error": None
        }

        try:
            resp = None
            for attempt in (1, 2):  # one retry absorbs transient timeouts that would otherwise look like missing pages
                try:
                    resp = await page.goto(current_url, wait_until="domcontentloaded", timeout=self.page_timeout_ms)
                    break
                except Exception:
                    if attempt == 2:
                        raise
            if resp:
                page_entry["status"] = resp.status
            await wait_for_stable(page, 6000)
            if urlparse(page.url).hostname != self.parsed_base.hostname:
                page_entry["status"] = 401
                page_entry["error"] = f"Redirected away from the portal to {urlparse(page.url).hostname} (session lost?)"
                return page_entry
            await self._expand_interactive_menus(page)

            page_entry["title"] = await page.title()

            # Extract DOM components, links, and documents
            extracted = await page.evaluate('''() => {
                const headings = Array.from(document.querySelectorAll('h1, h2, h3, h4')).map(h => ({
                    level: h.tagName.toLowerCase(),
                    text: h.textContent.trim()
                })).filter(h => h.text.length > 0);

                const allLinks = Array.from(document.querySelectorAll('a[href]')).map(a => ({
                    text: (a.innerText || a.textContent || '').trim().replace(/\\s+/g, ' '),
                    href: a.href,
                    target: a.target || ''
                })).filter(l => l.href.length > 0 && !l.href.startsWith('javascript:'));

                const interactive = {
                    buttons: document.querySelectorAll('button, input[type="submit"], input[type="button"], .btn').length,
                    forms: document.querySelectorAll('form').length,
                    inputs: document.querySelectorAll('input, select, textarea').length,
                    dropdowns: document.querySelectorAll('select, .dropdown, [data-bs-toggle="dropdown"]').length,
                    tables: document.querySelectorAll('table').length
                };

                return { headings, allLinks, interactive };
            }''')

            # The document library is often an iframe file manager: collect links from embedded frames too.
            for frame in page.frames:
                if frame == page.main_frame or not frame.url or frame.url == "about:blank":
                    continue
                try:
                    extracted["allLinks"].extend(await frame.evaluate(
                        """() => Array.from(document.querySelectorAll('a[href]')).map(a => ({
                            text: (a.innerText || a.textContent || '').trim().replace(/\\s+/g, ' '), href: a.href, target: a.target || ''
                        })).filter(l => l.href && !l.href.startsWith('javascript:'))"""))
                except Exception:
                    continue

            page_entry["headings"] = extracted.get("headings", [])
            page_entry["interactive_elements"] = extracted.get("interactive", {})

            # Filter links into internal, external, and documents
            doc_extensions = [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".csv"]

            for link in extracted.get("allLinks", []):
                href = link["href"]
                parsed_href = urlparse(href)

                # Check if document
                # A file manager's folder pages (.../filemanager/dialog.php?...fldr=/...) are navigation, not documents.
                is_folder_view = "filemanager" in parsed_href.path.lower() or parsed_href.path.lower().endswith("dialog.php")
                is_doc = any(parsed_href.path.lower().endswith(ext) for ext in doc_extensions) or ("download" in href.lower() and not is_folder_view)
                if is_doc:
                    doc_item = {
                        "name": link["text"] or parsed_href.path.split("/")[-1],
                        "url": href,
                        "source_page": current_url
                    }
                    page_entry["documents"].append(doc_item)
                    self.discovered_documents.append(doc_item)
                elif parsed_href.hostname == self.parsed_base.hostname:
                    norm = self._normalize_url(href)
                    if norm and norm not in page_entry["internal_links"]:
                        page_entry["internal_links"].append(norm)
                else:
                    ext_item = {
                        "text": link["text"],
                        "url": href,
                        "source_page": current_url
                    }
                    page_entry["external_links"].append(ext_item)
                    self.discovered_external_links.append(ext_item)

        except Exception as e:
            page_entry["status"] = 500
            page_entry["error"] = str(e)

        return page_entry

    async def crawl(self, page: Page) -> Dict[str, Any]:
        """Executes recursive breadth-first crawl of the portal."""
        queue: List[tuple[str, int]] = []
        if self.only_paths is not None:
            for path in self.only_paths:
                url = urljoin(self.base_url, path.lstrip("/")) if not path.startswith("http") else path
                if url not in self.visited_urls:
                    self.visited_urls.add(url)
                    queue.append((url, self.max_depth))  # at max depth: no link following
        else:
            queue.append((self.base_url, 0))
            self.visited_urls.add(self.base_url)
            self.visited_urls.add(self.base_url.rstrip("/"))  # links to the home page usually omit the trailing slash
            # Always include key standard portal pages if not discovered automatically
            initial_targets = ["applications.html", "user-manuals.html", "ordering-guides.html", "publisher.html", "sitemap.html"]
            for target in initial_targets:
                target_url = urljoin(self.base_url, target)
                if target_url not in self.visited_urls:
                    queue.append((target_url, 1))
                    self.visited_urls.add(target_url)

        while queue and len(self.manifest) < self.max_pages:
            current_url, depth = queue.pop(0)

            if self.on_page:
                self.on_page(len(self.manifest) + 1, min(self.max_pages, len(self.manifest) + 1 + len(queue)), current_url)
            page_entry = await self.inspect_single_page(page, current_url, depth)
            self.manifest.append(page_entry)

            # Discover child routes if within max_depth
            if depth < self.max_depth:
                for next_url in page_entry["internal_links"]:
                    if next_url not in self.visited_urls and len(self.visited_urls) < (self.max_pages * 2):
                        self.visited_urls.add(next_url)
                        queue.append((next_url, depth + 1))

        self.truncated = bool(queue)
        return {
            "base_url": self.base_url,
            "truncated": self.truncated,
            "total_pages_discovered": len(self.manifest),
            "pages": self.manifest,
            "total_documents_discovered": len(self.discovered_documents),
            "documents": self.discovered_documents,
            "external_links_count": len(self.discovered_external_links)
        }

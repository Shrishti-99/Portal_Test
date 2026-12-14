"""
Recursive Portal Discovery Engine
Systematically discovers all accessible pages, menus, submenus, forms,
buttons, hyperlinks, and documents using depth-controlled recursive crawling.
Maintains an authoritative discovery manifest.
"""

import asyncio
from typing import Dict, List, Set, Any, Optional
from urllib.parse import urlparse, urljoin, urldefrag
from playwright.async_api import Page, BrowserContext


class DiscoveryEngine:
    def __init__(
        self,
        base_url: str,
        max_depth: int = 3,
        max_pages: int = 40,
        page_timeout_ms: int = 30000
    ):
        self.base_url = base_url.rstrip("/") + "/"
        self.parsed_base = urlparse(self.base_url)
        self.max_depth = max_depth
        self.max_pages = max_pages
        self.page_timeout_ms = page_timeout_ms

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
            resp = await page.goto(current_url, wait_until="domcontentloaded", timeout=self.page_timeout_ms)
            if resp:
                page_entry["status"] = resp.status
            await page.wait_for_timeout(1000)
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

            page_entry["headings"] = extracted.get("headings", [])
            page_entry["interactive_elements"] = extracted.get("interactive", {})

            # Filter links into internal, external, and documents
            doc_extensions = [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".csv"]

            for link in extracted.get("allLinks", []):
                href = link["href"]
                parsed_href = urlparse(href)

                # Check if document
                is_doc = any(parsed_href.path.lower().endswith(ext) for ext in doc_extensions) or "filemanager" in href or "download" in href.lower()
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
        queue: List[tuple[str, int]] = [(self.base_url, 0)]
        self.visited_urls.add(self.base_url)

        # Always include key standard portal pages if not discovered automatically
        initial_targets = ["applications.html", "user-manuals.html", "ordering-guides.html", "publisher.html", "sitemap.html"]
        for target in initial_targets:
            target_url = urljoin(self.base_url, target)
            if target_url not in self.visited_urls:
                queue.append((target_url, 1))
                self.visited_urls.add(target_url)

        while queue and len(self.manifest) < self.max_pages:
            current_url, depth = queue.pop(0)

            print(f"[DISCOVERY] Crawling ({len(self.manifest) + 1}/{self.max_pages}) [Depth {depth}]: {current_url}")
            page_entry = await self.inspect_single_page(page, current_url, depth)
            self.manifest.append(page_entry)

            # Discover child routes if within max_depth
            if depth < self.max_depth:
                for next_url in page_entry["internal_links"]:
                    if next_url not in self.visited_urls and len(self.visited_urls) < (self.max_pages * 2):
                        self.visited_urls.add(next_url)
                        queue.append((next_url, depth + 1))

        return {
            "base_url": self.base_url,
            "total_pages_discovered": len(self.manifest),
            "pages": self.manifest,
            "total_documents_discovered": len(self.discovered_documents),
            "documents": self.discovered_documents,
            "external_links_count": len(self.discovered_external_links)
        }

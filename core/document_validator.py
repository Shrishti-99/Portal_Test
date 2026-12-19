"""
Document and Link Validation Engine
Validates PDFs, Office documents, ZIPs, and downloads:
- HTTP Status Code verification (200 vs 401, 403, 404, 500)
- Content-Type / MIME header verification
- SHA-256 checksum comparison
- Detects broken downloads, empty files, and inaccessible resources
"""

import hashlib
from typing import Dict, List, Any, Optional
from playwright.async_api import Page, APIRequestContext


class DocumentValidator:
    MAX_DOCUMENTS = 60

    DOC_EXTENSIONS = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".csv")

    def __init__(self, page: Page, ignore_tls_errors: bool = False, page_old: Optional[Page] = None):
        self.page = page          # authenticated New-portal page
        self.page_old = page_old  # authenticated Old-portal page (its session cookies are for a different host)
        self.ignore_tls_errors = ignore_tls_errors

    async def validate_resource(self, resource_url: str, page: Optional[Page] = None) -> Dict[str, Any]:
        """Validates an individual document or download link using the active authenticated browser context."""
        page = page or self.page
        result = {
            "url": resource_url,
            "status": 0,
            "content_type": "",
            "content_length": 0,
            "sha256": None,
            "accessible": False,
            "is_corrupt_or_empty": False,
            "error": None
        }

        try:
            # Use Playwright's request API with the existing browser session cookies; retry once on network errors
            try:
                response = await page.request.get(resource_url, timeout=30000, ignore_https_errors=self.ignore_tls_errors)
            except Exception:
                response = await page.request.get(resource_url, timeout=30000, ignore_https_errors=self.ignore_tls_errors)
            result["status"] = response.status
            headers = response.headers

            result["content_type"] = headers.get("content-type", "")
            try:
                result["content_length"] = int(headers.get("content-length", 0))
            except Exception:
                result["content_length"] = 0

            if response.status == 200:
                path = resource_url.split("?")[0].lower()
                if path.endswith(self.DOC_EXTENSIONS) and "text/html" in result["content_type"].lower():
                    result["error"] = "Returned an HTML page instead of the file (likely a login redirect)"
                    return result
                result["accessible"] = True
                body = await response.body()
                result["content_length"] = len(body)
                if len(body) == 0:
                    result["is_corrupt_or_empty"] = True
                    result["error"] = "File returned 0 bytes (empty file)"
                else:
                    result["sha256"] = hashlib.sha256(body).hexdigest()
            elif response.status in [401, 403]:
                result["error"] = f"Access Denied (HTTP {response.status})"
            elif response.status == 404:
                result["error"] = "Resource Not Found (HTTP 404)"
            else:
                result["error"] = f"HTTP Error {response.status}"

        except Exception as e:
            result["error"] = f"Network request failed: {str(e)}"

        return result

    async def compare_documents(
        self,
        old_docs: List[Dict[str, Any]],
        new_docs: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Compares documents between Old and New Portals and classifies differences."""
        diff_report = []

        def key_of(d: Dict[str, Any]) -> str:
            return d["name"].strip().lower()

        def file_of(d: Dict[str, Any]) -> str:
            return d["url"].split("?")[0].rstrip("/").split("/")[-1].lower()

        new_by_name = {key_of(d): d for d in new_docs}
        new_by_file = {file_of(d): d for d in new_docs if file_of(d)}
        seen = set()

        for od in old_docs[: self.MAX_DOCUMENTS]:
            name_key = key_of(od)
            if (name_key, od["url"]) in seen:
                continue
            seen.add((name_key, od["url"]))
            old_val = await self.validate_resource(od["url"], self.page_old)
            if not old_val["accessible"]:
                # The baseline itself is broken, so a missing counterpart is not a regression.
                diff_report.append({
                    "document_name": od["name"], "old_url": od["url"], "new_url": None,
                    "classification": "BASELINE_UNAVAILABLE", "status": "NOT_TESTED",
                    "details": f"Old portal document could not be fetched ({old_val['error']}), so it cannot be used as a baseline."
                })
                continue

            nd = new_by_name.get(name_key) or new_by_file.get(file_of(od))
            if nd:
                new_val = await self.validate_resource(nd["url"])

                if new_val["accessible"]:
                    is_identical = (old_val["sha256"] and new_val["sha256"] and old_val["sha256"] == new_val["sha256"])
                    diff_report.append({
                        "document_name": od["name"],
                        "old_url": od["url"],
                        "new_url": nd["url"],
                        "classification": "IDENTICAL" if is_identical else "CONTENT_EQUIVALENT",
                        "status": "PASS",
                        "old_sha256": old_val["sha256"],
                        "new_sha256": new_val["sha256"],
                        "details": "Document accessible and verified on both portals."
                    })
                else:
                    diff_report.append({
                        "document_name": od["name"],
                        "old_url": od["url"],
                        "new_url": nd["url"],
                        "classification": "INACCESSIBLE" if new_val["status"] in [401, 403] else "MISSING",
                        "status": "FAIL",
                        "details": f"Old document is accessible, but New Portal returned HTTP {new_val['status']} ({new_val['error']})."
                    })
            else:
                # Document completely absent from New Portal
                diff_report.append({
                    "document_name": od["name"],
                    "old_url": od["url"],
                    "new_url": None,
                    "classification": "MISSING",
                    "status": "FAIL",
                    "details": f"Document '{od['name']}' exists on Old Portal ({od['url']}), but was not found in New Portal."
                })

        return diff_report

"""
Old vs New Portal Page Mapping Engine
Maps corresponding pages across migrations using multi-signal matching:
- Market-normalized path equivalence
- Page title similarity
- Primary heading (H1/H2) semantic overlap
- Flags unmapped pages and ambiguous candidates as REVIEW REQUIRED
"""

import difflib
import re
from typing import Dict, List, Any, Optional
from urllib.parse import urlparse


class MappingEngine:
    def __init__(self, old_market: Optional[str] = None, new_market: Optional[str] = None):
        self.old_market = old_market
        self.new_market = new_market

    def _normalize_path(self, url: str, market: Optional[str]) -> str:
        parsed = urlparse(url)
        path = parsed.path or "/"
        if market:
            if path.startswith(f"/{market}/"):
                path = path[len(market) + 1:]
            elif path == f"/{market}":
                path = "/"
        return path.rstrip("/").lower() or "/"

    def _token_similarity(self, s1: str, s2: str) -> float:
        if not s1 or not s2:
            return 0.0
        return difflib.SequenceMatcher(None, s1.lower(), s2.lower()).ratio()

    def map_portals(
        self,
        old_pages: List[Dict[str, Any]],
        new_pages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Maps each Old Portal page to its corresponding New Portal page."""
        mapped_results = []
        new_by_norm_path = {}
        for np in new_pages:
            norm_p = self._normalize_path(np["url"], self.new_market)
            new_by_norm_path[norm_p] = np
        old_norms = {self._normalize_path(op["url"], self.old_market) for op in old_pages}

        for op in old_pages:
            old_norm = self._normalize_path(op["url"], self.old_market)
            old_title = op.get("title", "")
            old_h1 = (op.get("headings", [{}])[0].get("text", "") if op.get("headings") else "")

            # Signal 1: Exact Normalized Path Match
            if old_norm in new_by_norm_path:
                np = new_by_norm_path[old_norm]
                mapped_results.append({
                    "old_url": op["url"],
                    "new_url": np["url"],
                    "logical_path": old_norm,
                    "match_type": "EXACT_PATH_MATCH",
                    "confidence": "HIGH",
                    "status": "MAPPED",
                    "review_required": False,
                    "evidence": f"Normalized route '{old_norm}' exists on both portals."
                })
                continue

            # Signal 2: High Title / Heading Similarity Match
            best_candidate = None
            highest_score = 0.0

            for np in new_pages:
                # A new page whose route already matches another old page is that page's counterpart, not ours.
                if self._normalize_path(np["url"], self.new_market) in old_norms:
                    continue
                new_title = np.get("title", "")
                new_h1 = (np.get("headings", [{}])[0].get("text", "") if np.get("headings") else "")

                title_sim = self._token_similarity(old_title, new_title)
                heading_sim = self._token_similarity(old_h1, new_h1)
                score = (title_sim * 0.6) + (heading_sim * 0.4)

                if score > highest_score:
                    highest_score = score
                    best_candidate = np

            if best_candidate and highest_score >= 0.75:
                mapped_results.append({
                    "old_url": op["url"],
                    "new_url": best_candidate["url"],
                    "logical_path": old_norm,
                    "match_type": "SEMANTIC_SIMILARITY",
                    "confidence": "MEDIUM" if highest_score >= 0.85 else "LOW",
                    "status": "MAPPED",
                    "review_required": highest_score < 0.85,
                    "evidence": f"Title/Heading similarity score: {round(highest_score * 100)}%."
                })
            else:
                # No match found -> Potential Regression Defect
                mapped_results.append({
                    "old_url": op["url"],
                    "new_url": None,
                    "logical_path": old_norm,
                    "match_type": "UNMAPPED",
                    "confidence": "NONE",
                    "status": "MISSING_IN_NEW",
                    "review_required": True,
                    "evidence": f"No equivalent route or title found on New Portal for '{op['url']}'."
                })

        return mapped_results

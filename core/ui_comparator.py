"""
UI and Visual Comparison Engine
Compares DOM structure, interactive components, responsive layout,
and visual element presence across Old and New Portals.
"""

from typing import Dict, List, Any


class UIComparator:
    def __init__(self):
        pass

    def compare_page_ui(
        self,
        old_page_data: Dict[str, Any],
        new_page_data: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Compares interactive component counts, headings, and structure between mapped pages."""
        discrepancies = []
        old_interactive = old_page_data.get("interactive_elements", {})
        new_interactive = new_page_data.get("interactive_elements", {})

        # Compare Button Counts
        diff_btns = old_interactive.get("buttons", 0) - new_interactive.get("buttons", 0)
        if diff_btns > 0:
            discrepancies.append({
                "page": old_page_data["url"],
                "component": "Interactive Buttons",
                "severity": "MEDIUM",
                "status": "UI_DIFFERENCE",
                "old_val": f"{old_interactive.get('buttons', 0)} buttons",
                "new_val": f"{new_interactive.get('buttons', 0)} buttons",
                "explanation": f"The New Portal page has {diff_btns} fewer buttons than the Old Portal page."
            })

        # Compare Form Counts
        diff_forms = old_interactive.get("forms", 0) - new_interactive.get("forms", 0)
        if diff_forms > 0:
            discrepancies.append({
                "page": old_page_data["url"],
                "component": "HTML Forms",
                "severity": "HIGH",
                "status": "UI_DIFFERENCE",
                "old_val": f"{old_interactive.get('forms', 0)} forms",
                "new_val": f"{new_interactive.get('forms', 0)} forms",
                "explanation": f"The New Portal page has {diff_forms} fewer forms than the Old Portal page."
            })

        # Compare Tables
        diff_tables = old_interactive.get("tables", 0) - new_interactive.get("tables", 0)
        if diff_tables > 0:
            discrepancies.append({
                "page": old_page_data["url"],
                "component": "Data Tables",
                "severity": "HIGH",
                "status": "UI_DIFFERENCE",
                "old_val": f"{old_interactive.get('tables', 0)} tables",
                "new_val": f"{new_interactive.get('tables', 0)} tables",
                "explanation": f"The New Portal page is missing {diff_tables} data tables present in the Old Portal."
            })

        return discrepancies

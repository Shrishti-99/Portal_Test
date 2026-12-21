"""SOP-derived starter manifest. Ids are deliberately 0 (invalid) so a run is blocked until the operator fills real ids."""

from typing import Any, Dict


def example_manifest() -> Dict[str, Any]:
    return {
        "market": "mmuk",
        "environment": "acceptance",
        "ticket": "",
        "approver": "",
        "old_backend_url": "https://portal.mazdaeur.com/contao",
        "new_backend_url": "https://mmuk.portal.mazdaeur.com/contao",
        "inventory_views": [
            {"name": "Page tree (SOP 3)", "do": "page"},
            {"name": "Frontend modules (SOP 5-9)", "do": "themes", "table": "tl_module", "id": 1},
        ],
        "changes": [
            {
                "id": "root-suffix", "sop": "4.1", "title": "Root page: URL suffix .html, language matches old portal",
                "source": {"do": "page", "id": 0, "label": "old market root"},
                "target": {"do": "page", "id": 0, "label": "new market root"},
                "fields": {"urlSuffix": ".html"},
                "compare": {"language": "language"},
            },
            {
                "id": "hero-section", "sop": "6.1", "title": "Home article: move header image to hero_section",
                "target": {"do": "article", "id": 0, "label": "Home article"},
                "fields": {"inColumn": "hero_section"},
                "depends_on": ["root-suffix"],
            },
            {
                "id": "social-icons", "sop": "5.1", "title": "Header social icons: approved pages in approved order",
                "source": {"do": "themes", "table": "tl_module", "id": 0, "label": "old social module"},
                "target": {"do": "themes", "table": "tl_module", "id": 0, "label": "Header - Social Icons"},
                "fields": {"pages": {"value": "", "widget": "hidden"}},
                "depends_on": ["root-suffix"],
            },
            {
                "id": "hero-asset", "sop": "6.1", "manual": True, "title": "Upload the approved hero image",
                "instructions": "Upload the approved hero asset to the public uploads folder, then select it in the header-image content element. Hero CSS class must be confirmed with the configuration owner first (SOP 16.1).",
            },
            {
                "id": "translations", "sop": "12", "manual": True, "title": "Import approved translation files",
                "instructions": "Use the approved translation package for each language. Do not machine-translate business/legal content (SOP 12.2).",
            },
            {
                "id": "role-sync", "sop": "13", "manual": True, "title": "Role synchronisation (MUM owner)",
                "instructions": "Request the MUM owner to confirm and run the approved role sync. The agent never creates, deletes or changes roles (SOP 13).",
            },
        ],
    }

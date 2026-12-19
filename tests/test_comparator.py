import pytest

from comparator import PortalComparator
from core.config import RunSettings


@pytest.fixture
def comparator():
    return PortalComparator(
        "https://portal.mazdaeur.com/mme/", "https://mme.portal.mazdaeur.com/", "user", "pw",
        settings=RunSettings(headless=True))


def test_market_extraction(comparator):
    assert comparator.old_market == "mme"
    assert comparator.new_market == "mme"
    assert comparator._extract_market("https://portal.mazdaeur.com/") is None
    assert comparator._extract_market("https://www.portal.mazdaeur.com/") is None


def test_logical_url_strips_market_prefix(comparator):
    assert comparator.normalize_logical_url("https://portal.mazdaeur.com/mme/user-manuals.html", True) == "/user-manuals.html"
    assert comparator.normalize_logical_url("https://mme.portal.mazdaeur.com/user-manuals.html", False) == "/user-manuals.html"
    assert comparator.normalize_logical_url("https://portal.mazdaeur.com/mme/", True) == "/"
    assert comparator.normalize_logical_url("https://other.example.com/app/", True) == "https://other.example.com/app"


def test_to_new_url(comparator):
    assert comparator._to_new_url("https://portal.mazdaeur.com/mme/user-manuals.html") == "https://mme.portal.mazdaeur.com/user-manuals.html"


def test_fuzzy_catalog_match_tolerates_small_wording_changes(comparator):
    old = {"title": "Customer Relationship Management", "acronym": "", "direct_url": "https://x.mazdaeur.com/crm"}
    new = {"title": "Customer Relationship Management ", "acronym": "", "direct_url": "https://y.mazdaeur.com/other"}
    other = {"title": "Warranty", "acronym": "", "direct_url": "https://y.mazdaeur.com/w"}
    assert comparator._find_new_match(old, [other, new], {}, set()) is new
    assert comparator._find_new_match({"title": "Totally Different Tool", "acronym": "", "direct_url": "https://a.mazdaeur.com/z"}, [other, new], {}, set()) is None


def test_ui_discrepancy_direction(comparator):
    removed = comparator._ui_discrepancies({"has_search_box": True}, {"has_search_box": False})
    added = comparator._ui_discrepancies({"has_search_box": False}, {"has_search_box": True})
    same = comparator._ui_discrepancies({"has_search_box": True}, {"has_search_box": True})
    assert removed[0]["verdict"] == "UI Feature Removed"
    assert added[0]["verdict"] == "New UX Control Added"
    assert same == []

import json

import pytest

from core.config import RunSettings, load_ignore_rules
from core.mapping_engine import MappingEngine
from core.run_store import diff_runs, load_report, previous_run, save_run
from core.security import validate_portal_url
from reports.report_generator import ReportGenerator, make_fingerprint


def test_url_validation():
    assert validate_portal_url("https://mme.portal.mazdaeur.com/") == "https://mme.portal.mazdaeur.com/"
    for bad in ("http://portal.mazdaeur.com/", "https://evil.example.com/", "https://portal.mazdaeur.com.evil.com/",
                "https://user:pw@portal.mazdaeur.com/", "file:///etc/passwd"):
        with pytest.raises(ValueError):
            validate_portal_url(bad)


def test_settings_validation_and_clamping():
    s = RunSettings(test_mode="quick", max_pages=9999, slow_mo_ms=-5, languages=[" HU ", ""])
    assert s.test_mode == "QUICK" and s.max_pages == 300 and s.slow_mo_ms == 0 and s.languages == ["hu"]
    with pytest.raises(ValueError):
        RunSettings(test_mode="NOPE")
    assert RunSettings().headless is False  # foreground by default


def test_ignore_rules_defaults_and_user_extension(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"ignored_hosts": ["tracker.example.com"], "ignored_message_patterns": ["custom noise"]}))
    rules = load_ignore_rules(path)
    assert rules.host_ignored("www.googletagmanager.com") and rules.host_ignored("tracker.example.com")
    assert rules.failure_ignored("net::ERR_ABORTED")
    assert rules.message_ignored("Some CUSTOM NOISE happened") and not rules.message_ignored("TypeError: x is undefined")


def test_low_confidence_title_matches_are_flagged_for_review():
    old = [{"url": "https://portal.mazdaeur.com/mme/a.html", "title": "Order guide", "headings": [{"text": "Order guide"}]}]
    new = [{"url": "https://mme.portal.mazdaeur.com/b.html", "title": "Order guides", "headings": [{"text": "Order guides"}]}]
    result = MappingEngine("mme", "mme").map_portals(old, new)[0]
    assert result["match_type"] == "SEMANTIC_SIMILARITY"
    exact = MappingEngine("mme", "mme").map_portals(old, [{"url": "https://mme.portal.mazdaeur.com/a.html", "title": "x", "headings": []}])[0]
    assert exact["match_type"] == "EXACT_PATH_MATCH" and exact["confidence"] == "HIGH"


def _report(run_id, titles):
    gen = ReportGenerator()
    missing = [{"title": t, "category": "Applications Catalog"} for t in titles]
    report = gen.build_full_report(
        summary={"old_portal_url": "https://portal.mazdaeur.com/mme/", "new_portal_url": "https://mme.portal.mazdaeur.com/"},
        mapped_pages=[], detailed_items=[], missing_items=missing, errors=[], ui_discrepancies=[], new_additions=[],
        mismatches=[], document_diffs=[], functional_results=[], readiness={"verdict": "NOT READY FOR PRODUCTION"},
        meta={"run_id": run_id, "generated_at": "now"})
    return report


def test_run_persistence_and_diff(tmp_path):
    first, second = _report("20260101-000001", ["A", "B"]), _report("20260101-000002", ["B", "C"])
    save_run(first, tmp_path)
    assert load_report("20260101-000001", tmp_path)["run_id"] == "20260101-000001"
    prev = previous_run(first["summary"]["old_portal_url"], first["summary"]["new_portal_url"], "20260101-000002", tmp_path)
    diff = diff_runs(second, prev)
    assert diff["new"] == ["Missing Feature: C"] and diff["resolved"] == ["Missing Feature: A"] and diff["persistent_count"] == 1
    assert diff_runs(second, None) is None


def test_fingerprint_ignores_market_prefix_and_whitespace():
    assert make_fingerprint("Buttons", "Control  missing", "https://portal.mazdaeur.com/mme/user.html") == \
        make_fingerprint("buttons", "control missing", "https://portal.mazdaeur.com/xyz/user.html")


def test_report_never_contains_credentials():
    report = _report("20260101-000003", ["A"])
    assert "password" not in json.dumps(report).lower()


def test_crawler_skips_logout_query_variants_and_sibling_apps():
    from core.discovery_engine import DiscoveryEngine
    eng = DiscoveryEngine("https://portal.mazdaeur.com/mme/")
    assert eng._normalize_url("https://portal.mazdaeur.com/mme/applications.html?view=list") == "https://portal.mazdaeur.com/mme/applications.html"
    assert eng._normalize_url("https://portal.mazdaeur.com/mme/logout.html") is None
    assert eng._normalize_url("https://portal.mazdaeur.com/explorer/logout") is None
    assert eng._normalize_url("https://portal.mazdaeur.com/explorer") is None
    assert eng._normalize_url("https://portal.mazdaeur.com/mme/user-manuals.html") == "https://portal.mazdaeur.com/mme/user-manuals.html"
    assert eng._normalize_url("https://other.example.com/mme/x.html") is None


def test_file_manager_folder_pages_are_not_documents():
    """The Old portal's iframe file manager exposes folders as dialog.php?...fldr= links: navigation, not downloadable files."""
    import asyncio
    from core.discovery_engine import DiscoveryEngine

    class FakePage:
        url = "https://portal.mazdaeur.com/mmdk/"
        frames: list = []
        main_frame = None

        async def goto(self, *a, **k):
            class R: status = 200
            return R()

        async def wait_for_timeout(self, *a): pass
        async def title(self): return "t"

        async def evaluate(self, js, *a):
            if "allLinks" in js:
                return {"headings": [], "interactive": {}, "allLinks": [
                    {"text": "dialog.php", "href": "https://portal.mazdaeur.com/mmdk/vendor/filemanager/dialog.php?fldr=/X&lang=da", "target": ""},
                    {"text": "Manual", "href": "https://portal.mazdaeur.com/mmdk/files/manual.pdf", "target": ""}]}
            return None

    FakePage.main_frame = FakePage
    eng = DiscoveryEngine("https://portal.mazdaeur.com/mmdk/")
    entry = asyncio.run(eng.inspect_single_page(FakePage(), "https://portal.mazdaeur.com/mmdk/", 0))
    assert [d["name"] for d in entry["documents"]] == ["Manual"]

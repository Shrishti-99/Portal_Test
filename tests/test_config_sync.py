import json

import pytest

from contao_config.driver import backend_candidates
from contao_config.export import report_to_csv, report_to_html
from contao_config.sync import ConfigSync, SyncSettings, clean_label, diff_lists, market_code
from config_api import EVIDENCE_FILE, RUN_ID, load_config_report
from test_contao_config import FakeBackend, FakeDriver, aio, field

OLD_BE, NEW_BE = "https://old.example.test/contao", "https://new.example.test/contao"


def page_rec(kind="regular", suffix="", language="en"):
    return {"type": field(kind, "select", ["regular", "root"]), "urlSuffix": field(suffix), "language": field(language, "select", ["en", "hu"])}


def module_rec(pages="", order=None):
    return {"pages": field(pages, "hidden"), "orderPages": field(pages if order is None else order, "hidden")}


def site(pages, modules, articles=(), roots=None, nav=None, lists=None, **backend_kw):
    """pages: [(id, label, kind)]; modules: [(id, label, pages)]; articles: [(id, label, section, options)]."""
    records, ls = {}, dict(lists or {})
    ls[("page", None, None)] = [{"id": i, "label": l} for i, l, _ in pages]
    for i, _, kind in pages:
        records[("page", None, i)] = page_rec(kind, suffix=".html" if (roots or {}).get(i) == "ok" else "")
    ls[("themes", None, None)] = [{"id": 1, "label": "Default theme"}]
    ls[("themes", "tl_module", 1)] = [{"id": i, "label": l} for i, l, _ in modules]
    ls[("themes", "tl_layout", 1)] = []
    for i, _, pgs in modules:
        records[("themes", "tl_module", i)] = module_rec(pgs)
    ls[("article", None, None)] = [{"id": i, "label": l} for i, l, _, _ in articles]
    for i, _, section, options in articles:
        records[("article", "tl_article", i)] = {"inColumn": field(section, "select", list(options))}
    return FakeBackend(records, ls, nav=nav or [], **backend_kw)


NAV = [{"do": "page", "label": "Site structure"}, {"do": "urgent", "label": "Urgent messages"}]
SECTIONS = ["header", "main", "hero_section"]


def standard(new_over=None):
    old = site(
        [(100, "MMUK", "root"), (101, "Home", "regular"), (102, "Social media", "regular"), (103, "Facebook [facebook]", "regular"),
         (104, "Instagram", "regular"), (105, "Unsubscribe", "regular")],
        [(11, "Header - Social Icons (navigation)", "104,103"), (12, "Header - Utility Icons", "101"), (13, "Footer Column 1", "101")],
        roots={100: "ok"}, nav=NAV,
        lists={("urgent", None, None): [{"id": i, "label": f"u{i}"} for i in range(4)]})
    kw = dict(
        pages=[(200, "MMUK", "root"), (201, "Home", "regular"), (202, "Social media", "regular"), (203, "Facebook", "regular"), (204, "Instagram", "regular")],
        modules=[(21, "Header - Social Icons", ""), (22, "Header - Utility Icons", "201")],
        articles=[(301, "Home article", "header", SECTIONS)], nav=NAV,
        lists={("urgent", None, None): [{"id": i, "label": f"u{i}"} for i in range(3)]})
    kw.update(new_over or {})
    return old, site(**kw)


def make_sync(old, new, mode, tmp, url="https://mme.portal.mazdaeur.com/"):
    async def factory(label, _url):
        return FakeDriver(old if label.startswith("OLD") else new)

    settings = SyncSettings(mode=mode, headless=True, old_backend_url=OLD_BE, new_backend_url=NEW_BE)
    return ConfigSync("https://portal.mazdaeur.com/mme/", url, "user", "secret-pw", settings=settings, runs_dir=tmp,
                      run_id="cfg-test", driver_factory=factory)


def by_id(report):
    return {i["id"]: i for i in report["items"]}


# ---------------------------------------------------------------- helpers
def test_clean_label_diff_and_market():
    assert clean_label("Facebook [facebook]") == "Facebook" and clean_label("Header (navigation)") == "Header"
    d = diff_lists([{"label": "Home"}, {"label": "Press [x]"}, {"label": "Gone"}], [{"label": "home"}, {"label": "Press"}, {"label": "Press"}, {"label": "New"}])
    assert d["missing_in_new"] == ["Gone"] and d["extra_in_new"] == ["New"] and d["ambiguous"] == ["Press"]
    assert market_code("https://mme.portal.mazdaeur.com/") == "mme" and market_code("https://portal.mazdaeur.com/mmuk/") == "mmuk"


def test_contao_backend_addresses_follow_the_portal_layout():
    assert backend_candidates("https://mmdk.portal.mazdaeur.com/") == ["https://mmdk.portal.mazdaeur.com/contao"]
    assert backend_candidates("https://portal.mazdaeur.com/mmdk/") == ["https://portal.mazdaeur.com/mmdk/contao"]
    assert backend_candidates("https://portal.mazdaeur.com/mmdk") == ["https://portal.mazdaeur.com/mmdk/contao"]
    assert backend_candidates("https://portal.mazdaeur.com/mmdk/contao") == ["https://portal.mazdaeur.com/mmdk/contao"]
    assert "https://portal.mazdaeur.com/contao" not in backend_candidates("https://portal.mazdaeur.com/mmdk/en/")   # the site root is a different Contao
    assert backend_candidates("https://portal.mazdaeur.com/mmdk/en/")[0] == "https://portal.mazdaeur.com/mmdk/contao"


# ---------------------------------------------------------------- check access
def test_check_access_proves_sign_in_and_read_access_without_comparing_or_writing(tmp_path):
    old, new = standard()
    report = aio(make_sync(old, new, "CHECK", tmp_path).run())
    items = by_id(report)
    assert report["verdict"].startswith("ACCESS OK")
    assert items["access-old"]["status"] == "ALREADY_OK" and items["access-new"]["status"] == "ALREADY_OK"
    assert "page(s)" in items["access-new"]["message"]
    assert old.saves == 0 and new.saves == 0
    assert "page-tree" not in items and "plan" not in report and report["tiles"]["planned"] == 0


def test_check_access_with_an_administrator_account_only_warns(tmp_path):
    old, new = standard(dict(nav=NAV + [{"do": "user", "label": "Users"}]))
    report = aio(make_sync(old, new, "CHECK", tmp_path).run())
    assert report["verdict"].startswith("ACCESS OK") and by_id(report)["account-rights"]["status"] == "REVIEW"


# ---------------------------------------------------------------- apply
def test_apply_auto_configures_what_the_sop_defines_and_reports_the_rest(tmp_path):
    old, new = standard()
    report = aio(make_sync(old, new, "APPLY_AUTO", tmp_path).run())
    items = by_id(report)
    assert items["root-suffix"]["status"] == "APPLIED" and items["social-icons"]["status"] == "APPLIED"
    assert items["hero-section"]["status"] == "APPLIED"
    assert new.records[("page", None, 200)]["urlSuffix"]["value"] == ".html"
    # old ids 104,103 (Instagram, Facebook) are mapped to the new ids by title, keeping the old order
    assert new.records[("themes", "tl_module", 21)]["pages"]["value"] == "204,203"
    assert new.records[("themes", "tl_module", 21)]["orderPages"]["value"] == "204,203"
    assert new.records[("article", "tl_article", 301)]["inColumn"]["value"] == "hero_section"
    assert old.saves == 0                                            # the old portal is never written
    assert items["utility-icons"]["status"] == "ALREADY_OK" and items["root-language"]["status"] == "ALREADY_OK"
    assert items["page-tree"]["status"] == "REVIEW" and "Unsubscribe" in items["page-tree"]["details"]["missing_in_new"]
    assert items["footer-col-1"]["status"] == "REVIEW" and items["frontend-modules"]["status"] == "REVIEW"
    assert "Footer Column 1" in items["frontend-modules"]["details"]["missing_in_new"]
    row = items["data-collections"]["details"]["rows"][0]
    assert (row["old"], row["new"], row["status"]) == (4, 3, "REVIEW")
    assert all(items[m]["status"] == "MANUAL" for m in ("hero-asset", "news-modules", "translations", "role-sync"))
    assert report["tiles"]["applied"] == 3 and report["tiles"]["needs_human"] >= 8 and report["tiles"]["problems"] == 0
    assert "human decision" in report["verdict"]
    assert [i["sop"] for i in report["items"]] == sorted([i["sop"] for i in report["items"]], key=lambda s: tuple(int(x) for x in s.split(".")))
    assert (tmp_path / "cfg-test" / "report.json").exists() and (tmp_path / "cfg-test" / "changelog.jsonl").exists()
    assert items["social-icons"]["evidence"].keys() >= {"old", "new", "before_save", "after"}
    assert "secret-pw" not in json.dumps(report)


def test_plan_mode_saves_nothing(tmp_path):
    old, new = standard()
    report = aio(make_sync(old, new, "PLAN", tmp_path).run())
    items = by_id(report)
    assert [items[i]["status"] for i in ("root-suffix", "social-icons", "hero-section")] == ["PLANNED"] * 3
    assert new.saves == 0 and old.saves == 0 and report["tiles"]["planned"] == 3 and report["tiles"]["applied"] == 0
    assert new.records[("themes", "tl_module", 21)]["pages"]["value"] == ""
    assert items["social-icons"]["fields"][0]["desired"] == "204,203"


def test_ask_mode_waits_for_each_approval(tmp_path):
    old, new = standard()
    sync = make_sync(old, new, "APPLY_ASK", tmp_path)

    async def scenario():
        import asyncio
        task = asyncio.create_task(sync.run())
        seen = []
        while not task.done():
            step = sync.runner.pending_approval if sync.runner else None
            if step and step not in seen:
                seen.append(step)
                assert new.saves == len(seen) - 1               # nothing is saved before its approval
                assert sync.decide(step, "skip" if step == "hero-section" else "approve")
            await asyncio.sleep(0.02)
        return seen, task.result()

    seen, report = aio(scenario())
    items = by_id(report)
    assert seen == ["root-suffix", "social-icons", "hero-section"]
    assert items["hero-section"]["status"] == "SKIPPED" and items["social-icons"]["status"] == "APPLIED"
    assert new.records[("article", "tl_article", 301)]["inColumn"]["value"] == "header"


# ---------------------------------------------------------------- never guess
def test_ambiguous_page_titles_block_the_page_list_change(tmp_path):
    old, new = standard({"pages": [(200, "MMUK", "root"), (203, "Facebook", "regular"), (213, "Facebook", "regular"), (204, "Instagram", "regular")]})
    report = aio(make_sync(old, new, "APPLY_AUTO", tmp_path).run())
    item = by_id(report)["social-icons"]
    assert item["status"] == "REVIEW" and "Facebook" in item["details"]["unmapped"]
    assert new.records[("themes", "tl_module", 21)]["pages"]["value"] == ""


def test_missing_new_page_means_no_partial_list(tmp_path):
    old, new = standard({"pages": [(200, "MMUK", "root"), (204, "Instagram", "regular")]})
    item = by_id(aio(make_sync(old, new, "APPLY_AUTO", tmp_path).run()))["social-icons"]
    assert item["status"] == "REVIEW" and item["details"]["unmapped"] == ["Facebook"]


def test_two_matching_modules_are_never_picked(tmp_path):
    old, new = standard({"modules": [(21, "Header - Social Icons", ""), (23, "Header - Social Icons copy", ""), (22, "Header - Utility Icons", "201")]})
    item = by_id(aio(make_sync(old, new, "APPLY_AUTO", tmp_path).run()))["social-icons"]
    assert item["status"] == "REVIEW" and "found 1 in old and 2 in new" in item["message"]


def test_unidentifiable_root_is_review_and_nothing_is_written(tmp_path):
    old, new = standard({"pages": [(200, "AAA", "root"), (210, "BBB", "root"), (201, "Home", "regular"), (203, "Facebook", "regular"), (204, "Instagram", "regular")]})
    report = aio(make_sync(old, new, "APPLY_AUTO", tmp_path, url="https://zz.portal.mazdaeur.com/").run())
    assert by_id(report)["root-page"]["status"] == "REVIEW"
    assert new.records[("page", None, 200)]["urlSuffix"]["value"] == ""


def test_several_legacy_header_articles_are_not_guessed(tmp_path):
    old, new = standard({"articles": [(301, "Home article", "header", SECTIONS), (302, "Other", "header", SECTIONS)]})
    item = by_id(aio(make_sync(old, new, "APPLY_AUTO", tmp_path).run()))["hero-section"]
    assert item["status"] == "REVIEW" and "2 articles" in item["message"]
    assert new.records[("article", "tl_article", 301)]["inColumn"]["value"] == "header"


def test_theme_without_hero_section_is_review(tmp_path):
    old, new = standard({"articles": [(301, "Home article", "header", ["header", "main"])]})
    assert by_id(aio(make_sync(old, new, "APPLY_AUTO", tmp_path).run()))["hero-section"]["status"] == "REVIEW"


def test_failed_readback_rolls_back_and_stops_later_steps(tmp_path):
    old, new = standard({"ignore": {"pages"}})
    report = aio(make_sync(old, new, "APPLY_AUTO", tmp_path).run())
    items = by_id(report)
    assert items["root-suffix"]["status"] == "APPLIED"
    assert items["social-icons"]["status"] == "FAILED" and "Read-back mismatch" in items["social-icons"]["message"]
    assert items["hero-section"]["status"] == "BLOCKED"
    assert new.records[("themes", "tl_module", 21)]["pages"]["value"] == ""
    assert report["tiles"]["problems"] == 2 and report["verdict"].startswith("STOPPED")


def test_one_unreadable_area_does_not_stop_the_others(tmp_path):
    old, new = standard()
    del new.lists[("themes", None, None)]                          # the module listing fails
    report = aio(make_sync(old, new, "PLAN", tmp_path).run())
    items = by_id(report)
    assert items["root-suffix"]["status"] == "PLANNED" and items["page-tree"]["status"] == "REVIEW"
    assert items["social-icons"]["status"] == "REVIEW"


# ---------------------------------------------------------------- export and API safety
def test_exports_are_safe_and_complete(tmp_path):
    old, new = standard()
    report = aio(make_sync(old, new, "APPLY_AUTO", tmp_path).run())
    report["items"][0]["message"] = '<script>alert(1)</script> =HYPERLINK("x")'
    report["items"][0]["title"] = "=cmd|calc"
    csv_text = report_to_csv(report)
    assert "'=cmd|calc" in csv_text and csv_text.count("\n") > len(report["items"])
    assert "Header - Social Icons" not in csv_text or "pages" in csv_text
    html_text = report_to_html(report, tmp_path / "cfg-test" / "evidence")
    assert "<script>alert(1)" not in html_text and "&lt;script&gt;" in html_text
    assert "data:image/jpeg;base64," in html_text and "Old portal" in html_text and "secret-pw" not in html_text


def test_run_id_and_evidence_names_are_strictly_validated(tmp_path):
    assert RUN_ID.match("cfg-20261222-101010") and not RUN_ID.match("../x") and not RUN_ID.match("cfg-1/../2")
    for ok in ("social-icons_old.jpg", "root-suffix_after_rollback.jpg"):
        assert EVIDENCE_FILE.match(ok)
    for bad in ("../a_old.jpg", "a_old.png", "a_other.jpg", "a/b_old.jpg"):
        assert not EVIDENCE_FILE.match(bad)
    assert load_config_report("../../etc", tmp_path) is None and load_config_report("cfg-1", tmp_path) is None

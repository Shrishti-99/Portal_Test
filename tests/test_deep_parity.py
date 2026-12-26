import asyncio

from core.deep_parity import DeepParityEngine, _n, compare_order


def test_normalisation_ignores_case_accents_punctuation_and_optionally_digits():
    assert _n("Konto-Beállítások:") == _n("konto beallitasok")
    assert _n("Updated 12/03/2025", mask_digits=True) == _n("Updated 01/04/2026", mask_digits=True)
    assert _n("Row 12") != _n("Row 13")


def test_compare_order_reports_missing_added_and_order():
    res = compare_order(["Home", "Apps", "Docs"], ["home", "Docs", "Apps", "News"])
    assert res["missing"] == []
    assert res["added"] == ["News"]
    assert res["moved"] == 1 and res["order_diffs"]
    assert compare_order(["A", "B"], ["A"])["missing"] == ["B"]


def test_digit_masking_prevents_false_missing_for_dynamic_text():
    assert compare_order(["News 12"], ["News 13"])["missing"] == ["News 12"]
    assert compare_order(["News 12"], ["News 13"], mask_digits=True)["missing"] == []


def _finding(engine, ctx, check="Control missing"):
    engine._add(ctx, "Buttons & Controls", check, "HIGH", "MISSING", "Present", "NOT FOUND", "x", "y")


def run_confirmed(engine, outcomes):
    """outcomes: list of booleans, whether the finding is produced on run 1, run 2, ..."""
    ctx = {"old_url": "o", "new_url": "n"}
    calls = iter(outcomes)

    async def check():
        if next(calls):
            _finding(engine, ctx)

    async def reload_pages():
        pass

    asyncio.run(engine._confirmed("test", check, reload_pages))


def test_finding_that_reproduces_is_kept_and_marked_confirmed():
    engine = DeepParityEngine(confirm=True)
    run_confirmed(engine, [True, True])
    assert len(engine.findings) == 1 and engine.findings[0]["confidence"] == "CONFIRMED"
    assert engine.suppressed == []


def test_flaky_finding_is_suppressed_and_recorded():
    engine = DeepParityEngine(confirm=True)
    run_confirmed(engine, [True, False])
    assert engine.findings == []
    assert len(engine.suppressed) == 1


def test_confirmation_can_be_disabled():
    engine = DeepParityEngine(confirm=False)
    run_confirmed(engine, [True])
    assert len(engine.findings) == 1


# ---------------------------------------------------------------- link-target matching (translations / rebrands)
from core.deep_parity import align_by_href, href_key

OLD_BASE, NEW_BASE = "https://portal.mazdaeur.com/mme/", "https://mme.portal.mazdaeur.com/"


def test_href_key_ignores_host_market_extension_and_social_rebrand():
    assert href_key("https://portal.mazdaeur.com/mme/logout.html", OLD_BASE) == href_key("https://mme.portal.mazdaeur.com/logout", NEW_BASE)
    assert href_key("https://twitter.com/mazda", "") == href_key("https://x.com/mazda", "")
    assert href_key("javascript:void(0)") == href_key("#top") == ""


def test_translated_links_are_aligned_not_missing():
    old = [{"text": "Terms of Use", "href": "https://portal.mazdaeur.com/mme/terms-of-use.html"}]
    new = [{"text": "Uvjeti korištenja", "href": "https://mme.portal.mazdaeur.com/terms-of-use.html"}]
    aligned, renames = align_by_href(old, new, OLD_BASE, NEW_BASE)
    assert renames == [("Terms of Use", "Uvjeti korištenja")]
    assert compare_order([x["text"] for x in old], [x["text"] for x in aligned])["missing"] == []


def _engine():
    e = DeepParityEngine(confirm=False)
    e.old_base, e.new_base = OLD_BASE, NEW_BASE
    return e


CTX = {"old_url": "o", "new_url": "n"}


def ctrl(label, href="", kind="link-button", region="header"):
    return {"kind": kind, "label": label, "href": href, "icon": "", "visible": True, "disabled": False, "region": region}


def test_control_matched_by_target_or_plain_link_is_not_missing():
    e = _engine()
    old = [ctrl("Logout", "https://portal.mazdaeur.com/mme/logout.html"), ctrl("Twitter", "https://twitter.com/mazda"),
           ctrl("Account settings", "https://portal.mazdaeur.com/mme/account.html"), ctrl("Gone", "https://portal.mazdaeur.com/mme/gone.html")]
    new = [ctrl("Odjava", "https://mme.portal.mazdaeur.com/logout"), ctrl("X", "https://x.com/mazda")]
    e.compare_controls(old, new, CTX, new_links=[{"text": "Moj račun", "href": "https://mme.portal.mazdaeur.com/account"}])
    missing = [f["check"] for f in e.findings if f["status"] == "MISSING"]
    assert len(missing) == 1 and "Gone" in missing[0]
    assert any(f["status"] == "RENAMED" for f in e.findings)


def test_same_control_in_several_regions_is_one_finding():
    e = _engine()
    e.compare_controls([ctrl("HOME", "", region="header"), ctrl("HOME", "", region="navigation")], [], CTX)
    assert len([f for f in e.findings if f["status"] == "MISSING"]) == 1


def test_brand_rename_is_not_a_missing_or_reordered_item():
    res = compare_order(["Home", "Twitter", "Logout"], ["Home", "X", "Logout"])
    assert res["missing"] == [] and res["added"] == [] and res["order_diffs"] == []


def test_hidden_duplicate_does_not_hide_a_visible_equivalent():
    e = _engine()
    old = [ctrl("Account settings", "https://portal.mazdaeur.com/mme/account", region="footer")]
    new = [{**ctrl("Account settings", "https://mme.portal.mazdaeur.com/account"), "visible": False}]
    e.compare_controls(old, new, CTX, new_links=[{"text": "Moj račun", "href": "https://mme.portal.mazdaeur.com/account", "visible": True}])
    assert not [f for f in e.findings if f["status"] == "HIDDEN"]


def test_anchor_and_root_links_never_align_unrelated_items():
    assert href_key("https://portal.mazdaeur.com/mme/applications.html#skip", OLD_BASE) == ""
    assert href_key("https://portal.mazdaeur.com/mme/", OLD_BASE) == ""
    old = [{"text": "Skip navigation", "href": "https://portal.mazdaeur.com/mme/applications.html#skip"}]
    new = [{"text": "APLIKACIJE", "href": "https://mme.portal.mazdaeur.com/applications"}]
    assert align_by_href(old, new, OLD_BASE, NEW_BASE)[1] == []


def test_text_rendered_differently_is_not_missing_content():
    e = _engine()
    e._blob = {"old": _n("CAR LOCK SYSTEMS GDPR"), "new": _n("Naziv CAR LOCK SYSTEMS 06-03-25 GDPR")}
    e.compare_list_area("Content Links", [{"text": "CAR LOCK SYSTEMS"}, {"text": "GDPR"}], [], CTX)
    assert e.findings == []
    e.compare_list_area("Content Links", [{"text": "Only on old"}], [], CTX)
    assert [f["status"] for f in e.findings] == ["MISSING"]


def test_logout_button_matches_translated_logout_link():
    e = _engine()
    e.compare_controls([ctrl("Logout", "", kind="input")], [], CTX, new_links=[{"text": "Odjava", "href": "https://mme.portal.mazdaeur.com/logout", "visible": True}])
    assert e.findings == []


def test_language_detector_noise_on_short_related_language_text():
    from core.visual_language import CONFUSABLE, _english_like
    assert _english_like("Contact & Press") and _english_like("Back to Top") and not _english_like("Odjavite se")
    assert "sl" in CONFUSABLE["hr"] and "de" in CONFUSABLE["hr"]


def test_controls_invisible_on_old_are_low_priority_not_high_missing():
    e = _engine()
    hidden = {**ctrl("CXU", "https://x.example.com/"), "visible": False}
    e.compare_controls([hidden, ctrl("Print page", kind="button")], [], CTX)
    by_status = {f["status"]: f for f in e.findings}
    assert by_status["MISSING"]["check"].count("Print page") == 1
    assert by_status["HIDDEN_MISSING"]["severity"] == "LOW" and "CXU" in by_status["HIDDEN_MISSING"]["check"]


def test_numbered_marks_are_unique_and_explained():
    e = _engine()
    e._add(CTX, "Buttons & Controls", "x", "HIGH", "MISSING", "a", "b", "c", "d",
           marks=e._label_marks("old", ["Print page", "print  PAGE", "Other"], "Missing on New portal"))
    marks = e._numbered_marks("old")
    assert [(m["n"], m["label"]) for m in marks] == [(1, "Print page"), (2, "Other")]
    assert all(m["note"] == "Missing on New portal" for m in marks)
    assert [r["k"] for r in e.findings[0]["marks"]] == ["printpage", "other"]


# ---------------------------------------------------------------- layout / position
def lay(kind, align, x=100):
    return {"kind": kind, "label": kind, "align": align, "x": x, "top": 900, "w": 300, "count": 5}


def test_pagination_on_the_other_side_is_a_layout_finding_with_marks_on_both_sides():
    e = _engine()
    e.compare_layout([lay("pagination", "right", 900), lay("page-title", "left")], [lay("pagination", "left", 130), lay("page-title", "left")], CTX)
    assert [(f["area"], f["status"], f["severity"]) for f in e.findings] == [("Layout / Position", "LAYOUT", "LOW")]
    f = e.findings[0]
    assert "right-aligned on Old, left-aligned on New" in f["check"]
    assert {m["side"] for m in f["marks"]} == {"old", "new"}
    assert f["marks"][0]["k"] == 'sel:[data-qa-lay="pagination"]'


def test_missing_pagination_is_medium_and_never_blocks_the_gate():
    e = _engine()
    e.compare_layout([lay("pagination", "right")], [], CTX)
    assert e.findings[0]["severity"] == "MEDIUM" and e.findings[0]["status"] == "MISSING"
    e2 = _engine()
    e2.compare_layout([lay("breadcrumb", "left")], [], CTX)      # breadcrumb absence is not reported at all
    assert e2.findings == []


def test_marks_are_identified_by_element_position_not_by_label():
    """Unlabeled dropdowns / radios used to be impossible to outline: identity is now the element's page position."""
    e = _engine()
    fields = [{"kind": "select", "label": "", "placeholder": "", "options": ["Mostly visited", "A-Z"], "p": "html > body:nth-child(2) > div:nth-child(1) > select:nth-child(3)", "t": "", "frame": "page"},
              {"kind": "radio", "label": "", "placeholder": "", "options": [], "p": "html > body:nth-child(2) > form:nth-child(2) > input:nth-child(1)", "t": "", "frame": "page"}]
    e.compare_fields(fields, [], CTX)
    assert len(e.findings) == 2
    keys = [f["marks"][0]["k"] for f in e.findings]
    assert all(k.startswith("e:") for k in keys) and keys[0] != keys[1]
    assert [m["label"] for m in e._numbered_marks("old")] == ["dropdown with options: Mostly visited, A-Z", "radio (no visible label)"]
    assert e._numbered_marks("old")[0]["path"].endswith("select:nth-child(3)")
    # two different unlabeled dropdowns are two different issues (so "expected" on one never hides the other)
    other = {**fields[0], "options": ["Hrvatski", "English"], "p": "html > body:nth-child(2) > select:nth-child(9)"}
    e2 = _engine(); e2.compare_fields([fields[0], other], [], CTX)
    assert e2.findings[0]["check"] != e2.findings[1]["check"]


def test_list_findings_outline_the_exact_items_including_order_changes():
    e = _engine()
    old = [{"text": "Terms", "href": "", "visible": True, "p": "p1", "t": "terms"}, {"text": "Privacy", "href": "", "visible": True, "p": "p2", "t": "privacy"}]
    new = [{"text": "Privacy", "href": "", "visible": True, "p": "q1", "t": "privacy"}, {"text": "Terms", "href": "", "visible": True, "p": "q2", "t": "terms"}]
    e.compare_list_area("Footer Links", old, new, CTX, text_fallback=False)
    f = e.findings[0]
    assert f["status"] == "ORDER_MISMATCH" and {m["side"] for m in f["marks"]} == {"old", "new"}
    assert {h["path"] for h in e._hl["old"]} == {"p1", "p2"} and {h["path"] for h in e._hl["new"]} == {"q1", "q2"}

from contao_config.sections import clean_label, diff_forms, match_records, shown


def f(value, ftype="text", options=None, label="", legend="", readonly=False):
    return {"type": ftype, "value": value, "label": label, "legend": legend, "readonly": readonly,
            "options": [{"value": v, "label": l} for v, l in (options or [])]}


def form(fields, legends=(), buttons=()):
    return {"found": True, "fields": fields, "legends": list(legends), "buttons": list(buttons)}


CTX = {"old_titles": {"10": "Home", "11": "Contact"}, "new_by_key": {"home": ["210"], "contact": ["211", "212"]}}


def names(items):
    return sorted(i["name"] for i in items)


def test_identical_fields_need_nothing_and_text_is_normalised():
    old = form({"title": f("About  us\r\n", label="Title"), "cssClass": f("x")})
    new = form({"title": f("About  us", label="Title"), "cssClass": f(" x ")})
    d = diff_forms(old, new, CTX)
    assert d["same"] == 2 and not (d["auto"] or d["ask"] or d["unsafe"] or d["new_fields"])


def test_similar_field_with_different_value_is_an_automatic_change():
    d = diff_forms(form({"description": f("Old text", "textarea", label="Description")}),
                   form({"description": f("", "textarea", label="Description")}), CTX)
    assert d["auto"][0]["name"] == "description" and d["auto"][0]["desired"] == "Old text" and d["auto"][0]["before"] == ""
    assert not d["ask"]


def test_select_values_are_compared_by_label_because_ids_differ():
    old = form({"layout": f("3", "select", [("", "-"), ("3", "Standard"), ("4", "Landing")], "Layout")})
    new = form({"layout": f("9", "select", [("", "-"), ("9", "Landing"), ("8", "Standard")], "Layout")})
    d = diff_forms(old, new, CTX)
    assert d["auto"][0]["desired"] == "8" and d["auto"][0]["desired_label"] == "Standard"
    same = diff_forms(old, form({"layout": f("8", "select", [("8", "Standard")], "Layout")}), CTX)
    assert same["same"] == 1 and not same["auto"]


def test_select_option_missing_in_new_is_unsafe_not_guessed():
    old = form({"robots": f("a", "select", [("a", "noindex")], "Robots")})
    new = form({"robots": f("b", "select", [("b", "index"), ("c", "follow")], "Robots")})
    d = diff_forms(old, new, CTX)
    assert not d["auto"] and "not available" in d["unsafe"][0]["reason"]


def test_page_references_are_mapped_by_title_and_never_guessed():
    old = form({"pages": f("10,11", "hidden", label="Pages"), "orderPages": f("10,11", "hidden")})
    new = form({"pages": f("", "hidden", label="Pages"), "orderPages": f("", "hidden")})
    d = diff_forms(old, new, CTX)                      # 'Contact' exists twice in the new portal
    assert not d["auto"] and "Contact" in d["unsafe"][0]["reason"]
    ctx = {"old_titles": CTX["old_titles"], "new_by_key": {"home": ["210"], "contact": ["211"]}}
    d = diff_forms(old, new, ctx)
    plans = {p["name"]: p for p in d["auto"]}
    assert plans["pages"]["desired"] == "210,211" and plans["pages"]["widget"] == "hidden"
    assert plans["orderPages"]["desired"] == "210,211"          # order field follows the page list


def test_protected_fields_are_never_copied():
    old = form({"published": f("1", "checkbox"), "dns": f("old.example.com"), "type": f("root", "select", [("root", "Root")]),
                "groups": f("1", "text"), "description": f("x")})
    new = form({"published": f("", "checkbox"), "dns": f("new.example.com"), "type": f("regular", "select", [("regular", "Regular")]),
                "groups": f("2", "text"), "description": f("y")})
    d = diff_forms(old, new, CTX)
    assert names(d["protected"]) == ["dns", "groups", "published", "type"] and names(d["auto"]) == ["description"]


def test_sensitive_fields_wait_for_approval():
    old = form({"alias": f("old-alias"), "language": f("hu", "select", [("hu", "Hungarian"), ("en", "English")]),
                "customTpl": f("nav_old"), "jumpTo": f("10", "hidden")})
    new = form({"alias": f("new-alias"), "language": f("en", "select", [("hu", "Hungarian"), ("en", "English")]),
                "customTpl": f("nav_new"), "jumpTo": f("", "hidden")})
    d = diff_forms(old, new, {"old_titles": {"10": "Home"}, "new_by_key": {"home": ["210"]}})
    assert names(d["ask"]) == ["alias", "customTpl", "jumpTo", "language"] and not d["auto"]
    assert next(p for p in d["ask"] if p["name"] == "jumpTo")["desired"] == "210"
    assert next(p for p in d["ask"] if p["name"] == "language")["desired_label"] == "Hungarian"


def test_fields_only_in_the_new_form_are_offered_to_the_operator():
    old = form({"title": f("a")})
    new = form({"title": f("a"), "robots": f("", "select", [("", "-"), ("index", "index,follow")], "Robots", "Meta"),
                "noteSecret": f("x", "hidden"), "locked": f("1", "text", readonly=True, label="Locked")})
    d = diff_forms(old, new, CTX)
    assert [x["name"] for x in d["new_fields"]] == ["robots"]
    nf = d["new_fields"][0]
    assert nf["type"] == "select" and nf["legend"] == "Meta" and len(nf["options"]) == 2


def test_new_fields_that_already_have_a_value_are_not_asked_again():
    old = form({"title": f("a")})
    filled = form({"title": f("a"), "robots": f("index", "select", [("", "-"), ("index", "index,follow")], "Robots"), "note": f("default text", label="Note")})
    d = diff_forms(old, filled, CTX)
    assert not d["new_fields"] and not d["ask"]          # set by an operator earlier, or a default of the new Contao


def test_renamed_field_is_found_by_its_label_and_needs_approval():
    old = form({"cssClass": f("hero", label="CSS class")})
    new = form({"class_names": f("", label="CSS class")})
    d = diff_forms(old, new, CTX)
    assert d["ask"][0]["name"] == "class_names" and d["ask"][0]["origin"] == "renamed" and d["ask"][0]["desired"] == "hero"
    assert not d["new_fields"] and not d["old_only"]


def test_old_only_fields_legends_and_buttons_are_reported():
    old = form({"legacy": f("x", label="Legacy")}, legends=["Title", "Expert settings"], buttons=["Save", "Save and close", "Save and new"])
    new = form({}, legends=["Title"], buttons=["Save", "Save and close"])
    d = diff_forms(old, new, CTX)
    assert d["old_only"] == [{"name": "legacy", "label": "Legacy"}]
    assert d["legends_missing"] == ["Expert settings"] and d["buttons_missing"] == ["Save and new"]


def test_unsupported_widgets_are_not_copied():
    old = form({"tags": f("a,b", "select-multiple"), "grp": f("1", "multi"), "file": f("uuid", "hidden")})
    new = form({"tags": f("", "select-multiple"), "grp": f("", "multi"), "file": f("", "hidden")})
    d = diff_forms(old, new, CTX)
    assert not d["auto"] and names(d["unsafe"]) == ["file", "grp", "tags"]


def test_checkbox_and_readonly_handling():
    d = diff_forms(form({"hide": f("1", "checkbox", label="Hide")}), form({"hide": f("", "checkbox", label="Hide")}), CTX)
    assert d["auto"][0]["desired"] == "1"
    d = diff_forms(form({"x": f("a")}), form({"x": f("b", readonly=True)}), CTX)
    assert not d["auto"] and "read-only" in d["unsafe"][0]["reason"]


def test_record_matching_pairs_only_unique_labels():
    old = [{"id": 1, "label": "Home [home]"}, {"id": 2, "label": "Press"}, {"id": 3, "label": "Press"}, {"id": 4, "label": "Gone"}]
    new = [{"id": 11, "label": "Home"}, {"id": 12, "label": "Press"}, {"id": 13, "label": "Extra"}]
    m = match_records(old, new)
    assert [(o["id"], n["id"]) for o, n in m["pairs"]] == [(1, 11)]
    assert m["ambiguous"] == ["Press"] and m["missing_in_new"] == ["Gone"] and m["extra_in_new"] == ["Extra"]
    assert clean_label("Home [home]") == "Home" and shown(f("1", "checkbox")) == "on"

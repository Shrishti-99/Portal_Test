import asyncio

from contao_config.sync import ConfigSync, SyncSettings
from test_contao_config import FakeBackend, FakeDriver, aio, field

OLD_BE, NEW_BE = "https://old.example.test/contao", "https://new.example.test/contao"
ROBOTS = [("", "-"), ("index", "index,follow"), ("noindex", "noindex,nofollow")]


def page(label_title, desc="", alias="", published="1", kind="regular", robots=None, layout="1", new_field=None, extra=None):
    rec = {"type": field(kind, "select", [("regular", "Regular"), ("root", "Root")], "Page type"),
           "title": field(label_title, label="Title"), "description": field(desc, "textarea", label="Description"),
           "alias": field(alias, label="Alias"), "published": field(published, "checkbox", label="Published"),
           "urlSuffix": field(".html" if kind == "root" else "", label="URL suffix"),
           "layout": field(layout, "select", [("1", "Standard"), ("2", "Landing")] if layout in ("1", "2") else [("7", "Standard"), ("8", "Landing")], "Layout"),
           "__legends__": ["Title and type", "Meta"], "__buttons__": ["Save"]}
    if robots is not None:
        rec["robots"] = field(robots, "select", ROBOTS, "Robots", "Meta")
    rec.update(extra or {})
    return rec


def backend(pages, **kw):
    """pages: [(id, label, record)] -> a fake backend with one page list and empty module/article/layout lists."""
    lists = {("page", None, None): [{"id": i, "label": l} for i, l, _ in pages], ("themes", None, None): [{"id": 1, "label": "Theme"}],
             ("themes", "tl_module", 1): [], ("themes", "tl_layout", 1): [], ("article", None, None): []}
    return FakeBackend({("page", None, i): r for i, _, r in pages}, lists, **kw)


def build(old, new, mode, tmp, **settings):
    async def factory(label, _url):
        return FakeDriver(old if label.startswith("OLD") else new)

    st = SyncSettings(mode=mode, headless=True, old_backend_url=OLD_BE, new_backend_url=NEW_BE, sections=["pages"], **settings)
    return ConfigSync("https://portal.mazdaeur.com/mme/", "https://mme.portal.mazdaeur.com/", "user", "pw", settings=st,
                      runs_dir=tmp, run_id="cfg-sec", driver_factory=factory)


def standard_sites():
    old = backend([(1, "MMUK", page("MMUK", kind="root")),
                   (2, "Contact", page("Contact", desc="Reach us", alias="contact-us", published="1", robots="index", layout="2")),
                   (3, "About", page("About", desc="About text", alias="about", published="1", robots="noindex", layout="1"))])
    def only_new():
        return {"searchable": field("", "select", [("", "-"), ("yes", "Yes"), ("no", "No")], "Searchable", "Meta")}

    new = backend([(101, "MMUK", page("MMUK", kind="root")),
                   (102, "Contact", page("Contact", desc="", alias="contact", published="", layout="7", extra=only_new())),
                   (103, "About", page("About", desc="About text", alias="about", published="", layout="7", robots="", extra=only_new()))])
    return old, new


async def drive(sync, answers):
    """Runs the sync; answers[qid] = (decision, value) is sent when that question is pending."""
    task = asyncio.create_task(sync.run())
    seen = []
    while not task.done():
        q = sync.pending_question
        if q and q["id"] not in seen:
            seen.append(q["id"])
            decision, value = answers.get(q["id"], ("skip", None))
            assert sync.answer_question(q["id"], decision, value) is None
        await asyncio.sleep(0.02)
    return seen, task.result()


def by_id(report):
    return {i["id"]: i for i in report["items"]}


def test_similar_fields_are_applied_automatically_per_record(tmp_path):
    old, new = standard_sites()
    report = aio(build(old, new, "APPLY_AUTO", tmp_path).run()) if False else aio(drive(build(old, new, "APPLY_AUTO", tmp_path), {}))[1]
    items = by_id(report)
    assert items["pages-102"]["status"] == "APPLIED"
    assert new.records[("page", None, 102)]["description"]["value"] == "Reach us"
    assert new.records[("page", None, 102)]["layout"]["value"] == "8"      # option id mapped by label: Landing
    assert new.records[("page", None, 103)]["description"]["value"] == "About text"
    assert "pages-103" not in items or items["pages-103"]["status"] != "APPLIED" or items["pages-103"]["fields"]
    assert new.records[("page", None, 102)]["published"]["value"] == ""     # protected: never copied
    assert new.records[("page", None, 102)]["alias"]["value"] == "contact"  # sensitive: not changed without approval
    assert old.saves == 0


def test_sensitive_and_new_fields_are_asked_and_applied_only_after_approval(tmp_path):
    old, new = standard_sites()
    sync = build(old, new, "APPLY_AUTO", tmp_path)
    seen, report = aio(drive(sync, {"q-pages-alias": ("apply", None), "q-pages-searchable-new": ("apply", "yes")}))
    items = by_id(report)
    assert set(seen) == {"q-pages-alias", "q-pages-searchable-new"}
    assert items["q-pages-alias"]["status"] == "APPLIED" and new.records[("page", None, 102)]["alias"]["value"] == "contact-us"
    # the field exists only on the new forms: the operator supplied one value, applied to every record that has it
    q = items["q-pages-searchable-new"]
    assert q["kind"] == "question" and q["status"] == "APPLIED" and q["message"].startswith("Applied to 2 of 2"), q["message"]
    assert [new.records[("page", None, i)]["searchable"]["value"] for i in (102, 103)] == ["yes", "yes"]
    assert old.saves == 0


def test_skipping_leaves_values_untouched(tmp_path):
    old, new = standard_sites()
    seen, report = aio(drive(build(old, new, "APPLY_AUTO", tmp_path), {"q-pages-alias": ("skip", None)}))
    items = by_id(report)
    assert items["q-pages-alias"]["status"] == "SKIPPED"
    assert new.records[("page", None, 102)]["alias"]["value"] == "contact"
    assert new.records[("page", None, 103)]["alias"]["value"] == "about"


def test_plan_mode_never_asks_and_never_writes(tmp_path):
    old, new = standard_sites()
    seen, report = aio(drive(build(old, new, "PLAN", tmp_path), {}))
    items = by_id(report)
    assert seen == [] and new.saves == 0
    assert items["pages-102"]["status"] == "PLANNED"
    assert "Not asked in plan mode" in items["q-pages-alias"]["message"] and items["q-pages-alias"]["status"] == "REVIEW"
    assert items["q-pages-alias"]["details"]["question"]["rows"][0]["proposed"] == "contact-us"


def test_invalid_answers_are_rejected(tmp_path):
    old, new = standard_sites()
    new.records[("page", None, 103)]["robots"] = field("", "select", ROBOTS, "Robots", "Meta")
    sync = build(old, new, "APPLY_AUTO", tmp_path)

    async def scenario():
        task = asyncio.create_task(sync.run())
        problems = []
        while not task.done():
            q = sync.pending_question
            if q and q["id"] == "q-pages-searchable-new" and not problems:
                problems.append(sync.answer_question(q["id"], "apply", "not-an-option"))
                problems.append(sync.answer_question("other-question", "apply", "x"))
                problems.append(sync.answer_question(q["id"], "apply", None))
                sync.answer_question(q["id"], "skip")
            elif q and q["id"] != "q-pages-searchable-new":
                sync.answer_question(q["id"], "skip")
            await asyncio.sleep(0.02)
        return problems

    problems = aio(scenario())
    assert problems[0] == "Choose one of the offered options" and "not waiting" in problems[1] and problems[2]


def test_record_changed_after_the_plan_is_never_overwritten(tmp_path):
    old, new = standard_sites()
    sync = build(old, new, "APPLY_AUTO", tmp_path)

    def hook(key):
        step = sync.runner.steps.get("pages-102") if sync.runner else None
        if key == ("page", None, 102) and step and step["status"] == "APPLYING":
            new.records[key]["description"]["value"] = "edited by a colleague"

    new.open_hook = hook
    seen, report = aio(drive(sync, {}))
    step = by_id(report)["pages-102"]
    assert step["status"] == "FAILED" and "changed after the plan" in step["message"]
    assert new.records[("page", None, 102)]["description"]["value"] == "edited by a colleague"
    assert new.saves == 0 and report["verdict"].startswith("STOPPED")


def test_side_effects_of_saving_are_reported(tmp_path):
    old, new = standard_sites()
    new.side_effect = {"title": "Rewritten by a Contao hook"}
    seen, report = aio(drive(build(old, new, "APPLY_AUTO", tmp_path), {}))
    step = by_id(report)["pages-102"]
    assert step["status"] == "APPLIED" and step["collateral"] == ["title"] and "WARNING" in step["message"]


def test_change_limit_protects_against_runaway_runs(tmp_path):
    old, new = standard_sites()
    seen, report = aio(drive(build(old, new, "APPLY_AUTO", tmp_path, max_changes=1), {}))
    items = by_id(report)
    limited = [i for i in report["items"] if "Change limit reached" in i["message"]]
    assert len(limited) >= 1 and report["tiles"]["applied"] == 1
    assert items["pages-summary"]["details"]["totals"]["auto"] >= 2


def test_summary_lists_unsafe_protected_missing_and_form_differences(tmp_path):
    old, new = standard_sites()
    old.records[("page", None, 2)]["__legends__"] = ["Title and type", "Meta", "Expert settings"]
    old.records[("page", None, 2)]["__buttons__"] = ["Save", "Save and new"]
    old.lists[("page", None, None)].append({"id": 4, "label": "Retired"})
    old.records[("page", None, 4)] = page("Retired")
    seen, report = aio(drive(build(old, new, "PLAN", tmp_path), {}))
    d = by_id(report)["pages-summary"]["details"]
    assert d["missing_in_new"] == ["Retired"] and d["totals"]["same"] > 0
    assert any(r["field"] == "Published" for r in d["protected"])
    assert d["form_differences"][0]["legends_missing"] == ["Expert settings"] and d["form_differences"][0]["buttons_missing"] == ["Save and new"]
    assert by_id(report)["pages-summary"]["status"] == "REVIEW"

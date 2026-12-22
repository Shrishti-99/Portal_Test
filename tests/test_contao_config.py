import asyncio
import json
import selectors
import time

import pytest

from contao_config.driver import ContaoError
from contao_config.manifest import ordered_changes, validate_manifest
from contao_config.runner import ConfigRunner


# The fake backend does no real I/O, so the tests run on a minimal loop that needs no loopback socket
# (the default Windows loop creates one, which locked-down environments block).
class _SleepSelector(selectors.BaseSelector):
    def register(self, fileobj, events, data=None):
        return selectors.SelectorKey(fileobj, 0, events, data)

    def unregister(self, fileobj):
        return selectors.SelectorKey(fileobj, 0, 0, None)

    def select(self, timeout=None):
        time.sleep(0.01 if timeout is None else min(max(timeout, 0), 0.01))
        return []

    def get_map(self):
        return {}


class _Loop(asyncio.SelectorEventLoop):
    def __init__(self):
        super().__init__(_SleepSelector())

    def _make_self_pipe(self):
        pass

    def _close_self_pipe(self):
        pass

    def _write_to_self(self):
        pass


def aio(coro):
    loop = _Loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------- in-memory Contao backend
class FakeBackend:
    def __init__(self, records, lists=None, ignore=(), reject=None, nav=None, open_hook=None, side_effect=None):
        self.records, self.lists, self.nav = records, lists or {}, nav or []
        self.ignore, self.reject = set(ignore), reject or {}   # reject: {field: error text}
        self.open_hook = open_hook                              # called with the record key on every open
        self.side_effect = side_effect or {}                    # {field: value} Contao itself rewrites on save
        self.saves = 0


def field(value, ftype="text", options=None, label=None, legend="", readonly=False):
    """options: plain strings, or (value, label) pairs."""
    return {"type": ftype, "value": value, "options": options or [], "label": label, "legend": legend, "readonly": readonly}


def _options(f):
    return [{"value": o, "label": o} if isinstance(o, str) else {"value": o[0], "label": o[1]} for o in f["options"]]


class FakeDriver:
    def __init__(self, backend):
        self.backend, self.key, self.pending = backend, None, {}

    async def login(self, *_a, **_k):
        return "fake"

    async def open_record(self, ref):
        key = (ref.do, ref.table, ref.id)
        if self.backend.open_hook:
            self.backend.open_hook(key)
        if key not in self.backend.records:
            raise ContaoError(f"No edit form for {key}")
        self.key, self.pending = key, {}

    async def read_field(self, name):
        rec = self.backend.records[self.key]
        if name.startswith("__") or name not in rec:
            return {"found": False, "reason": "control not found"}
        f = rec[name]
        return {"found": True, "type": f["type"], "value": self.pending.get(name, f["value"]), "selector": "#ctrl_" + name,
                "options": _options(f), "readonly": f.get("readonly", False)}

    async def read_values(self, names):
        return {n: await self.read_field(n) for n in names}

    async def read_form(self):
        rec = self.backend.records[self.key]
        fields = {n: {"type": f["type"], "value": self.pending.get(n, f["value"]), "options": _options(f), "readonly": f.get("readonly", False),
                      "label": f.get("label") or "", "legend": f.get("legend") or ""}
                  for n, f in rec.items() if not n.startswith("__")}
        return {"found": True, "fields": fields, "legends": rec.get("__legends__", []), "buttons": rec.get("__buttons__", [])}

    async def set_field(self, name, value, widget=None):
        info = await self.read_field(name)
        if not info["found"]:
            raise ContaoError(f"Field '{name}' not found")
        if info["type"] == "hidden" and widget != "hidden":
            raise ContaoError(f"Field '{name}' is a hidden/picker widget")
        if info["type"] == "select" and str(value) not in {o["value"] for o in info["options"]}:
            raise ContaoError(f"Option '{value}' is not available in '{name}'")
        self.pending[name] = str(value)

    async def highlight(self, name):
        pass

    async def save(self):
        self.backend.saves += 1
        rec = self.backend.records[self.key]
        errors = [msg for n, msg in self.backend.reject.items() if n in self.pending]
        if errors:
            return errors
        for n, v in self.pending.items():
            if n not in self.backend.ignore:
                rec[n]["value"] = v
        for n, v in self.backend.side_effect.items():
            if n in rec:
                rec[n]["value"] = v
        self.pending = {}
        return []

    async def screenshot(self, path):
        with open(path, "wb") as fh:
            fh.write(b"jpg")

    async def list_records(self, do, table, parent_id, expand=False):
        return self.backend.lists[(do, table, parent_id)]

    async def list_nav(self):
        return self.backend.nav

    async def detect_backend(self, portal_url):
        return portal_url.rstrip("/") + "/contao"


def manifest(changes=None, **over):
    base = {
        "market": "mmuk", "environment": "acceptance", "ticket": "MIG-1", "approver": "A. Reviewer",
        "old_backend_url": "https://old.example.test/contao", "new_backend_url": "https://new.example.test/contao",
        "changes": changes or [{
            "id": "root-suffix", "sop": "4.1", "title": "Root URL suffix",
            "target": {"do": "page", "id": 5}, "fields": {"urlSuffix": ".html"}}],
    }
    base.update(over)
    return base


def build(raw, mode, old=None, new=None, tmp=None, **kw):
    m, errors = validate_manifest(raw)
    assert not errors, errors
    old = old or FakeBackend({})
    new = new or FakeBackend({})
    old.name, new.name = "old", "new"

    async def factory(label, _url):
        return FakeDriver(old if label.startswith("OLD") else new)

    return ConfigRunner(m, mode, "user", "pw", run_id="t1", headless=True, runs_dir=tmp, driver_factory=factory, **kw), old, new


def run(runner):
    return aio(runner.run())


def page_records(suffix="", language="en"):
    return {("page", None, 5): {"urlSuffix": field(suffix), "language": field(language, "select", ["en", "hu"])}}


# ---------------------------------------------------------------- manifest rules
@pytest.mark.parametrize("patch,needle", [
    ({"environment": "production"}, "never changes production"),
    ({"old_backend_url": "http://old.example.test/contao"}, "https"),
    ({"password": "x"}, "credential-like"),
])
def test_manifest_top_level_rules(patch, needle):
    m, errors = validate_manifest(manifest(**patch))
    assert m is None and any(needle in e for e in errors)


@pytest.mark.parametrize("change,needle", [
    ({"fields": {"published": "1"}}, "can never be written"),
    ({"fields": {"groups": "1"}}, "can never be written"),
    ({"fields": {"language": {"from_source": "language"}}}, "no source record"),
    ({"target": {"do": "user", "id": 1}}, "not allowed"),
    ({"target": {"do": "page", "id": 0}}, "greater than or equal to 1"),
    ({"fields": {"x": ["a"]}}, "value must be"),
])
def test_change_rules(change, needle):
    base = {"id": "c1", "sop": "4.1", "title": "A change", "target": {"do": "page", "id": 5}, "fields": {"urlSuffix": ".html"}}
    base.update(change)
    m, errors = validate_manifest(manifest([base]))
    assert m is None and any(needle in e for e in errors), errors


def test_conflicts_cycles_and_unknown_dependencies_are_rejected():
    a = {"id": "aa", "sop": "4", "title": "A change", "target": {"do": "page", "id": 5}, "fields": {"urlSuffix": ".html"}}
    b = dict(a, id="bb")
    assert any("conflict" in e for e in validate_manifest(manifest([a, b]))[1])
    c = dict(a, id="cc", fields={"language": "en"}, depends_on=["dd"])
    d = dict(a, id="dd", fields={"language": "hu"}, target={"do": "page", "id": 6}, depends_on=["cc"])
    assert any("circular" in e for e in validate_manifest(manifest([c, d]))[1])
    assert any("unknown change" in e for e in validate_manifest(manifest([dict(a, depends_on=["zz"])]))[1])


def test_manual_steps_cannot_carry_executable_content():
    bad = {"id": "man", "sop": "13", "title": "Role sync", "manual": True, "instructions": "x", "target": {"do": "page", "id": 5}}
    assert validate_manifest(manifest([bad]))[0] is None


def test_order_follows_sop_sections_and_dependencies():
    def ch(i, sop, dep=()):
        return {"id": i, "sop": sop, "title": "Change " + i, "target": {"do": "page", "id": int(sop.split(".")[0]) + len(i)},
                "fields": {"language": "en"}, "depends_on": list(dep)}
    m, errors = validate_manifest(manifest([ch("footer", "8"), ch("root", "4.1"), ch("social", "5.1", ["footer"])]))
    assert not errors
    assert [c.id for c in ordered_changes(m)] == ["root", "footer", "social"]


# ---------------------------------------------------------------- propose (read-only)
def test_propose_builds_plan_and_saves_nothing(tmp_path):
    changes = [
        {"id": "root-suffix", "sop": "4.1", "title": "Root URL suffix", "target": {"do": "page", "id": 5},
         "source": {"do": "page", "id": 9}, "fields": {"urlSuffix": ".html"}, "compare": {"language": "language"}},
        {"id": "social", "sop": "5.1", "title": "Social icons module", "target": {"do": "page", "id": 5},
         "fields": {"nothing_here": "x"}, "depends_on": ["root-suffix"]},
        {"id": "role-sync", "sop": "13", "title": "Role sync", "manual": True, "instructions": "MUM owner runs it"},
    ]
    old = FakeBackend({("page", None, 9): {"language": field("hu", "select", ["en", "hu"])}})
    new = FakeBackend(page_records())
    r, _, new = build(manifest(changes), "PROPOSE", old, new, tmp_path)
    report = run(r)
    steps = {s["id"]: s for s in report["steps"]}
    assert steps["root-suffix"]["status"] == "PLANNED"
    assert steps["root-suffix"]["fields"][0]["before"] == "" and steps["root-suffix"]["fields"][0]["desired"] == ".html"
    assert steps["root-suffix"]["compare"][0] == {"field": "language", "source_field": "language", "new": "en", "old": "hu", "match": False}
    assert steps["social"]["status"] == "BLOCKED" and "not found" in steps["social"]["message"]
    assert steps["role-sync"]["status"] == "MANUAL"
    assert new.saves == 0 and report["verdict"].startswith("PLAN READY")
    assert (tmp_path / "t1" / "report.json").exists()


def test_already_correct_values_are_not_changed_and_compare_mismatch_needs_review(tmp_path):
    r, _, new = build(manifest(), "PROPOSE", new=FakeBackend(page_records(suffix=".html")), tmp=tmp_path)
    report = run(r)
    assert report["steps"][0]["status"] == "ALREADY_OK" and new.saves == 0

    raw = manifest([{"id": "lang-check", "sop": "4.1", "title": "Language check", "target": {"do": "page", "id": 5},
                     "source": {"do": "page", "id": 9}, "compare": {"language": "language"}}])
    old = FakeBackend({("page", None, 9): {"language": field("hu", "select", ["en", "hu"])}})
    r, *_ = build(raw, "PROPOSE", old, FakeBackend(page_records()), tmp_path)
    assert run(r)["steps"][0]["status"] == "REVIEW"


def test_value_copied_from_source_and_unknown_record_is_blocked(tmp_path):
    raw = manifest([{"id": "copy-lang", "sop": "4.1", "title": "Copy language", "target": {"do": "page", "id": 5},
                     "source": {"do": "page", "id": 9}, "fields": {"language": {"from_source": "language"}}},
                    {"id": "ghost", "sop": "5", "title": "Missing record", "target": {"do": "page", "id": 77}, "fields": {"language": "en"}}])
    old = FakeBackend({("page", None, 9): {"language": field("hu", "select", ["en", "hu"])}})
    r, *_ = build(raw, "PROPOSE", old, FakeBackend(page_records()), tmp_path)
    steps = {s["id"]: s for s in run(r)["steps"]}
    assert steps["copy-lang"]["fields"][0]["desired"] == "hu"
    assert steps["ghost"]["status"] == "BLOCKED" and "No edit form" in steps["ghost"]["message"]


# ---------------------------------------------------------------- apply (supervised)
def test_apply_requires_ticket_and_approver(tmp_path):
    m, _ = validate_manifest(manifest(ticket="", approver=""))
    with pytest.raises(ValueError):
        ConfigRunner(m, "APPLY_TEST", "u", "p", runs_dir=tmp_path)


async def _drive(runner, decisions):
    """Runs the runner and answers each approval request with the next decision."""
    task = asyncio.create_task(runner.run())
    answers, answered = iter(decisions), set()
    while not task.done():
        step = runner.pending_approval
        if step and step not in answered:
            answered.add(step)
            assert runner.decide(step, next(answers))
        await asyncio.sleep(0.02)
    return task.result()


def test_nothing_is_saved_until_the_human_approves_then_value_is_verified(tmp_path):
    r, _, new = build(manifest(), "APPLY_TEST", new=FakeBackend(page_records()), tmp=tmp_path)

    async def scenario():
        task = asyncio.create_task(r.run())
        for _ in range(200):
            if r.pending_approval:
                break
            await asyncio.sleep(0.05)
        assert r.pending_approval == "root-suffix"
        assert new.records[("page", None, 5)]["urlSuffix"]["value"] == "" and new.saves == 0
        assert r.steps["root-suffix"]["status"] == "AWAITING_APPROVAL"
        r.decide("root-suffix", "approve")
        return await task

    report = aio(scenario())
    step = report["steps"][0]
    assert step["status"] == "APPLIED" and step["fields"][0]["status"] == "VERIFIED"
    assert new.records[("page", None, 5)]["urlSuffix"]["value"] == ".html" and new.saves == 1
    log = [json.loads(l) for l in (tmp_path / "t1" / "changelog.jsonl").read_text().splitlines()]
    assert log[0]["event"] == "before" and log[0]["values"] == {"urlSuffix": ""} and log[1]["verified"] is True
    assert (tmp_path / "t1" / "evidence" / "root-suffix_after.jpg").exists()
    assert "password" not in json.dumps(report).lower() and "pw" not in json.dumps(report["steps"])


def test_skipped_change_blocks_its_dependents(tmp_path):
    raw = manifest([
        {"id": "root-suffix", "sop": "4.1", "title": "Root URL suffix", "target": {"do": "page", "id": 5}, "fields": {"urlSuffix": ".html"}},
        {"id": "child-lang", "sop": "5", "title": "Child language", "target": {"do": "page", "id": 5}, "fields": {"language": "hu"},
         "depends_on": ["root-suffix"]}])
    r, _, new = build(raw, "APPLY_TEST", new=FakeBackend(page_records()), tmp=tmp_path)
    report = aio(_drive(r, ["skip"]))
    steps = {s["id"]: s for s in report["steps"]}
    assert steps["root-suffix"]["status"] == "SKIPPED" and steps["child-lang"]["status"] == "BLOCKED"
    assert new.saves == 0


def test_readback_mismatch_is_rolled_back_and_stops_the_run(tmp_path):
    raw = manifest([
        {"id": "root-suffix", "sop": "4.1", "title": "Root URL suffix", "target": {"do": "page", "id": 5}, "fields": {"urlSuffix": ".html"}},
        {"id": "child-lang", "sop": "5", "title": "Child language", "target": {"do": "page", "id": 5}, "fields": {"language": "hu"}}])
    r, _, new = build(raw, "APPLY_TEST", new=FakeBackend(page_records(), ignore={"urlSuffix"}), tmp=tmp_path)
    report = aio(_drive(r, ["approve", "approve"]))
    steps = {s["id"]: s for s in report["steps"]}
    assert steps["root-suffix"]["status"] == "FAILED" and "Read-back mismatch" in steps["root-suffix"]["message"]
    assert steps["child-lang"]["status"] == "BLOCKED" and "stopped" in steps["child-lang"]["message"]
    assert report["verdict"].startswith("STOPPED")
    assert new.records[("page", None, 5)]["language"]["value"] == "en"   # later step never ran


def test_contao_validation_error_leaves_value_unchanged(tmp_path):
    r, _, new = build(manifest(), "APPLY_TEST", new=FakeBackend(page_records(), reject={"urlSuffix": "Invalid suffix"}), tmp=tmp_path)
    step = aio(_drive(r, ["approve"]))["steps"][0]
    assert step["status"] == "FAILED" and "Invalid suffix" in step["message"]
    assert new.records[("page", None, 5)]["urlSuffix"]["value"] == "" and "previous values verified" in step["message"]


def test_approve_all_remaining_applies_every_planned_change_without_prompts(tmp_path):
    raw = manifest([
        {"id": "root-suffix", "sop": "4.1", "title": "Root URL suffix", "target": {"do": "page", "id": 5}, "fields": {"urlSuffix": ".html"}},
        {"id": "child-lang", "sop": "5", "title": "Child language", "target": {"do": "page", "id": 5}, "fields": {"language": "hu"}}])
    r, _, new = build(raw, "APPLY_TEST", new=FakeBackend(page_records()), tmp=tmp_path)
    r.approve_all_remaining()
    report = aio(r.run())
    assert [s["status"] for s in report["steps"]] == ["APPLIED", "APPLIED"] and new.saves == 2


def test_manual_steps_keep_the_verdict_honest(tmp_path):
    raw = manifest([
        {"id": "root-suffix", "sop": "4.1", "title": "Root URL suffix", "target": {"do": "page", "id": 5}, "fields": {"urlSuffix": ".html"}},
        {"id": "role-sync", "sop": "13", "title": "Role sync", "manual": True, "instructions": "MUM owner"}])
    r, *_ = build(raw, "APPLY_TEST", new=FakeBackend(page_records()), tmp=tmp_path)
    r.approve_all_remaining()
    verdict = aio(r.run())["verdict"]
    assert "1 manual step" in verdict and "not claimed complete" in verdict


def test_cancel_while_waiting_changes_nothing(tmp_path):
    r, _, new = build(manifest(), "APPLY_TEST", new=FakeBackend(page_records()), tmp=tmp_path)

    async def scenario():
        task = asyncio.create_task(r.run())
        while not r.pending_approval:
            await asyncio.sleep(0.05)
        r.reporter.cancelled = True
        return await task

    report = aio(scenario())
    assert report["verdict"].startswith("CANCELLED") and new.saves == 0
    assert report["steps"][0]["status"] == "INTERRUPTED"


# ---------------------------------------------------------------- inventory
def test_inventory_diff_flags_missing_extra_and_ambiguous(tmp_path):
    raw = manifest(inventory_views=[{"name": "Page tree", "do": "page"}])
    old = FakeBackend({}, {("page", None, None): [{"id": 1, "label": "Home"}, {"id": 2, "label": "Contact"}, {"id": 3, "label": "Press"}]})
    new = FakeBackend({}, {("page", None, None): [{"id": 11, "label": "Home"}, {"id": 12, "label": "Press"}, {"id": 13, "label": "Press"}, {"id": 14, "label": "Other"}]})
    r, *_ = build(raw, "INVENTORY", old, new, tmp_path)
    assert run(r)["inventory"][0]["ambiguous_labels"] == ["Press"]
    inv = r.inventory[0]
    assert inv["missing_in_new"] == ["Contact"] and inv["extra_in_new"] == ["Other"]
    assert inv["matched"] == ["Home", "Press"]
    assert r.verdict.startswith("INVENTORY COMPLETE")
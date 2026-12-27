"""The worker settles any save whose reply does not prove its outcome."""

import re
from dataclasses import fields
from pathlib import Path
from typing import get_args

import pytest

from evermatter import save_protocol


def saved():
    return {
        "id": "save-1",
        "token": "token",
        "status": "saved",
        "reason": None,
        "field": None,
        "unplaced": [],
        "skew": None,
        "reply": None,
        "terminal": {
            "_terminal": "exomem.mutation-terminal", "version": 1, "ok": True, "state": "committed",
            "status": "committed", "terminal": True, "mutated": True, "request_id": "request",
            "receipt_id": None, "path": "Jetty.md", "warnings_count": 0, "leaf_result": {"path": "Jetty.md"},
        },
        "intents": [{"wrote": ["Jetty.md"], "created": ["Jetty.md"], "governed": "Jetty.md"}],
        "revision": 1,
        "timings": dict.fromkeys(("wall_ms", "cpu_ms", "wait_ms", "turn_ms", "turn_cpu_ms", "derive_ms"), 0.0),
    }


@pytest.mark.parametrize(("keys", "change"), [
    (("unexpected",), True),
    (("reason",), ...),
    (("timings",), []),
    (("timings", "turn_ms"), ...),
    (("timings", "turn_ms"), True),
    (("intents",), [{}]),
    (("intents",), [{"wrote": [], "created": [], "governed": None, "extra": None}]),
    (("terminal", "leaf_result"), ...),
    (("terminal", "leaf_result"), []),
    (("terminal", "leaf_result"), {}),
    (("terminal", "extra"), None),
    (("terminal", "state"), "queued"),
    (("terminal", "paths"), []),
])
def test_malformed_save_reply_goes_to_settlement_instead_of_reporting_saved(monkeypatch, keys, change):
    result = saved()
    part = result
    for name in keys[:-1]:
        part = part[name]
    if change is ...:
        del part[keys[-1]]
    else:
        part[keys[-1]] = change

    class Core:
        def call(self, frame, *_args, **_kwargs):
            return {**result, "id": frame["id"]}

    client = save_protocol.SaveClient("unused.sock")
    monkeypatch.setattr(client, "_checkout", lambda _deadline: Core())
    monkeypatch.setattr(client, "_checkin", lambda _connection: None)
    monkeypatch.setattr(client, "_fail", lambda _connection, _reason: None)
    reply = client.save(
        "create_note", {"title": "Jetty", "content": "The beacon was lit."}, token=result["token"],
        principal={}, store={}, given=save_protocol.Given.here(request_id="request", receipt_id=None), budget_ms=100,
    )
    assert (reply.status, reply.reason, reply.terminal) == ("unsettled", "engine_protocol", None)


@pytest.mark.parametrize(("status", "reason", "field"), [
    ("saved", None, None),
    ("answered", None, None),
    ("refused", "bad_frame", "args.title"),
    ("unsettled", "commit_unknown", None),
])
def test_well_formed_save_outcomes_keep_their_meaning(status, reason, field):
    answer = saved()
    answer.update(status=status, reason=reason, field=field)
    if status != "saved":
        answer.update(terminal=None, intents=[], revision=None)
    if status == "answered":
        answer["reply"] = {"ok": True}
    reply = save_protocol._read(answer, answer["token"])
    assert (reply.status, reply.reason, reply.field) == (status, reason, field)
    assert reply.terminal is answer["terminal"]


@pytest.mark.parametrize(("status", "reason", "field"), [
    ("refused", "other_reason", None),
    ("refused", "commit_unknown", None),
    ("refused", "bad_frame", None),
    ("unsettled", "bad_frame", "args.title"),
    ("unknown_kind", None, None),
])
def test_refusals_cannot_make_an_unknown_save_safe_to_retry(status, reason, field):
    answer = saved()
    answer.update(status=status, reason=reason, field=field, terminal=None, intents=[], revision=None)
    with pytest.raises(save_protocol.EngineFailure, match="engine_protocol"):
        save_protocol._read(answer, answer["token"])


def test_save_envelopes_use_the_same_fields_and_refusal_codes_in_rust_and_python():
    from evermatter import save_reply

    root = Path(__file__).resolve().parents[1] / "native/read-engine/src"
    rust = (root / "save/mod.rs").read_text(encoding="utf-8")
    reason = (root / "protocol.rs").read_text(encoding="utf-8")

    def struct(name, body=rust):
        return body.split(f"pub struct {name} {{\n", 1)[1].split("\n}", 1)[0]

    def names(name):
        return set(re.findall(r"^    pub (\w+):", struct(name), re.M))

    assert names("Given") == {field.name for field in fields(save_protocol.Given)}
    assert names("Reply") == set(save_reply.Reply.__required_keys__) == {"id", "token", *(
        field.name for field in fields(save_protocol.SaveReply)
    )}
    assert names("Timings") == set(save_reply.Timings.__required_keys__) == set(saved()["timings"])
    assert set(save_reply.Terminal.__required_keys__) == set(re.findall(
        r'^        \("([a-z_]+)", ', (root / "save/terminal.rs").read_text(encoding="utf-8"), re.M,
    ))
    refusal = rust.split("impl Refusal {", 1)[1].split("    pub fn status", 1)[0]
    common = reason.split("impl Reason {", 1)[1].split("\n}\n", 1)[0]
    assert set(get_args(save_reply.Refusal)) == set(re.findall(r'=> "([a-z0-9_]+)"', common + refusal))


def test_python_writes_all_rust_request_fields(monkeypatch):
    root = Path(__file__).resolve().parents[1] / "native/read-engine/src"
    pending = {}

    class Core:
        def call(self, frame, *_args, **_kwargs):
            pending.update(frame)
            return {**saved(), "id": frame["id"], "token": frame["token"]}

    client = save_protocol.SaveClient("unused.sock")
    monkeypatch.setattr(client, "_checkout", lambda _deadline: Core())
    monkeypatch.setattr(client, "_checkin", lambda _connection: None)
    reply = client.save(
        "create_note", {"title": "Jetty", "content": "The beacon was lit."}, token="token",
        principal={}, store={}, given=save_protocol.Given.here(request_id="request", receipt_id=None), budget_ms=100,
    )
    assert reply.status == "saved"
    assert set(pending) == {"op", *_wire_fields(root, "save/mod", "Request")} - {"unplaced", "skew", "prepared_inputs"}
    assert set(pending["digests"]) == _wire_fields(root, "save/wire", "SaveDigests")


def _wire_fields(root, module, name):
    """Read the fields serde names, including renamed fields used by the planners."""
    source = (root / f"{module}.rs").read_text(encoding="utf-8")
    fields = re.search(rf"\bstruct {name}(?:<[^>]+>)? \{{\n(.*?)\n\}}", source, re.S)[1]
    result = set()
    rename = None
    for line in fields.splitlines():
        if alias := re.search(r'#\[serde\(.*rename = "(\w+)"', line):
            rename = alias[1]
        elif member := re.match(r"    (?:pub(?:\(super\))? )?(\w+):", line):
            result.add(rename or member[1])
            rename = None
    return result


@pytest.mark.parametrize(("model", "wire"), [
    ("AddObservation", [("note/args", "Wire")]),
    ("CreateNote", [("note/args", "WireNote")]),
    ("EditNote", [(f"note/{kind}", "Wire") for kind in (
        "edit", "fields", "claim", "linked", "unlinked", "take", "reverted",
    )]),
    ("AddRecord", [("record/append", "Call")]),
    ("AddRecord", [("record/create", "Call")]),
    ("NewCollection", [("record/create", "Declared")]),
    ("EditRecord", [("record/edit", "Call")]),
    ("AddPlanItem", [("record/append", "PlanCall")]),
    ("EditPlanItem", [("record/edit", "PlanCall")]),
    ("SaveEpisode", [("source/recap", "Wire")]),
    ("SaveSource", [("source/original", "Wire")]),
    ("SaveEvidence", [("source/evidence", "Wire")]),
    ("UploadFile", [("source/mod", "UploadFile")]),
    ("FileHandle", [("source/filed", "Handle")]),
    ("TextEdit", [("note/edit", "Pair")]),
    ("Link", [("note/args", "WireLink")]),
])
def test_command_field_names_match_the_python_producer(model, wire):
    from evermatter import public_tools

    root = Path(__file__).resolve().parents[1] / "native/read-engine/src"
    assert set.union(*(_wire_fields(root, module, name) for module, name in wire)) == set(
        getattr(public_tools, model).model_fields
    )

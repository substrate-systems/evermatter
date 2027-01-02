"""Faults planted in the saves that the save core just made, to show that the audit's rules on the request see them.

A rule that calls every right save right (`save_audit_asked`) proves nothing until it finds a wrong one. So each save that a
rule judged is judged again with one fault in what the save left. The faults are what another program can get wrong when it
does the work of Python's writers: the page that it changes, a line of the text, white space, a link, the name, the kind or
the verdict of a unit, an entry of the header, the marks around it, a moment, the place of a new page or file, the bytes of
a file, the mark on a replaced note, the record that takes a change of classes back, a relation, a value of a row, the key
of a new one, its access marks, a field that a row gave its collection. They come from the text of the page alone, but for
the other page that a link or a request can name. A fault stands only in what the rule reads, but for those in the columns
of a stored row: they go into this run's own copy of the store and out of it again.

A fault is found when the audit names a difference. It counts as unjudged when the audit names none and says itself that it
did not judge that part of the save. Every other one is missed, and fails the run: also one that turns a save that was judged
into one that is not, because such a fault hides itself.

A save that the rules blame as it stands, or do not judge, gets no fault. It is named and counted beside the faults, because
otherwise nothing would say that its command has none. A blamed one fails the run: the core made each save as Python does, or
the run has failed for that already.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from collections.abc import Iterator, Mapping
from dataclasses import replace
from itertools import chain
from pathlib import Path
from typing import Any, NamedTuple

from evermatter import (
    episode_capture,
    kbdir,
    media_previews,
    memory_refs,
    page_ids,
    save_audit_child,
    save_audit_files,
    save_audit_names,
    save_audit_row,
    save_audit_saves,
    semantic_kinds,
    semantic_labels,
    semantic_language_registry,
    vault,
)
from evermatter import save_audit_asked as asked
from evermatter.collection_store import connection
from evermatter.save_audit import Order
from evermatter.save_audit_others import OTHER_PAGES

#: The most lines of one text that get a fault, those of the request first.
_LINES = 24
#: The reasons by which the audit says that it did not judge a part of a save.
_UNJUDGED = {  # nosemgrep: ep-word-dict -- the reasons that the rules give, by the part that a fault is in
    "file": (), "type": ("header", save_audit_files.FILE_TYPE), "preview": ("header", save_audit_files.PREVIEW),
    "shown": (save_audit_files.INSPECTED,),
    "text": (save_audit_files.INSPECTED,), "link": (save_audit_names.UNNAMED, save_audit_names.TO_SEVERAL, asked.LINKED_VALUE),
    "name": ("unit_name", "unit_kind"), "kind": ("unit_kind",), "verdict": ("unit_verdict",), "header": ("header",),
    "moment": ("moment",), "time": (save_audit_row.PAST_VALUE,), "target": (save_audit_names.TARGET,), "other": (OTHER_PAGES,),
    "relation": ("links",), "record": (), "place": (
        save_audit_names.PLACE, save_audit_names.PLACE_NUMBER, save_audit_names.SETTINGS_CHANGED, save_audit_names.EPISODE_PAGES,
        save_audit_files.FILE_NAME)}
#: The entries of a header that have a reason of their own.
_PARTS = {"original_content_type": "type", media_previews._INTENT_DIGEST: "preview",
          **dict.fromkeys(("inspection_status", "format", "rows"), "shown")}
_LINK, _TAG = re.compile(r"\[\[([^\]|#]*)([^\]|]*)(\|[^\]]*)?\]\]"), re.compile(r"\s#[^\s#]+")
#: The name of a unit at the end of its line, or in its row.
_NAME = re.compile(r"(?:\s\^|^- id: )([0-9A-Za-z-]+)$")
#: The heading and the category of a unit.
_HEADING, _CATEGORY = re.compile(r"^#{2,3} (\S.*)$"), re.compile(r"^- (?:\[(\w+)|category: (\w+))")
_MOMENTS = ("created", "updated", "captured")
_IDENTITIES = ("evermatter_id", "exomem_id")


class Fault(NamedTuple):
    """One thing wrong in what a save left: its name, the part that it is in, and the page, the place, the row or the relations
    with it. A save that hit another page or row than its request named is planted as the ``request`` for that other one."""

    name: str
    part: str
    texts: Mapping[str, str] = {}
    #: Where the page of the save stands instead.
    path: str | None = None
    row: tuple[dict[str, Any], str] | None = None
    relations: list[tuple[str, str, str]] | None = None
    request: Mapping[str, Any] | None = None
    #: One more page that the save wrote.
    wrote: str | None = None
    #: The files that it placed instead, each with its hash.
    originals: dict[str, str] | None = None
    #: The texts of the manifest around the write that gave the collection new fields.
    declared: tuple[tuple[str, str], ...] | None = None
    #: The row that the save brought back had not been taken back.
    stood: bool = False
    #: The key of the row instead.
    key: str | None = None
    #: The records of pointer writes that stand instead, by their ids. None for one that is gone.
    records: Mapping[str, dict[str, Any] | None] = {}


class _Standing(save_audit_row.StoredRows):
    """The rows of a store in which nobody took one back."""

    def _was_taken_back(self, row: int, version: int | None) -> bool:
        return False


class _Doctored(asked.Asked):
    """The audit's rules, which read a ``fault`` in place of what the save left."""

    fault = Fault("none", "text")
    #: The moment of the commit of a save whose page a fault moves.
    at: float | None = None
    #: The revision of the save that has the fault.
    revision: int | None = None

    def __init__(self, *given: Any) -> None:
        super().__init__(*given)
        read = self._classes._read
        self._classes._read = lambda record: (  # type: ignore[method-assign]
            self.fault.records[record] if record in self.fault.records else read(record))

    def _left(self, path: str | None, revision: int | None, earlier: str | None = None) -> str | None:
        return self.fault.texts[path] if path in self.fault.texts else super()._left(path, revision, earlier)

    def _proves(self, text: str, path: str, revision: int) -> bool:
        # A rule can ask for the text by the trail alone. The trail then has the hash of what the fault left, but only for this commit.
        if revision == self.revision and path in self.fault.texts:
            return text == self.fault.texts[path]
        return super()._proves(text, path, revision)

    def _request(self, save: save_audit_saves.Save) -> Any:
        command, args, earlier = super()._request(save)
        return command, {**args, **(self.fault.request or {})}, earlier

    def _committed(self, path: str | None, revision: int | None) -> float | None:
        return self.at if self.fault.path is not None else super()._committed(path, revision)

    def _relations_of(self, revision: int | None) -> list[tuple[str, str, str]]:
        return super()._relations_of(revision) if self.fault.relations is None else self.fault.relations

    def _held_by(self, path: str | None, name: str, revision: int | None) -> Any:
        found, earlier = super()._held_by(path, name, revision)
        return found if self.fault.relations is None else [*self.fault.relations], earlier

    def _stored_row(self, save: save_audit_saves.Save) -> Any:
        if self.fault.stood:
            return _Standing(self._conn, self._names, self._rows._manifest).read(save.leaf.get("audit_correlation"))
        row = super()._stored_row(save)
        if self.fault.declared is not None:
            row = replace(row, declared=self.fault.declared)
        if self.fault.key is not None:
            row = replace(row, key=self.fault.key)
        return row if self.fault.row is None else replace(row, values=self.fault.row[0], body=self.fault.row[1])


def planted(vault_root: Path, order: Order) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """By command and fault: how often it was planted, found and unjudged, and the first saves in which it was missed. And by
    command and what the rules say of a save that got no fault: how many there are, and the first ones."""
    found: dict[str, dict[str, Any]] = {}
    without: dict[str, dict[str, Any]] = {}
    with connection.staging_store(Path(order.store)) as conn:
        window = save_audit_saves.read(conn, order).window
        # What the daily audit gives its rules (`save_audit_child.audit`), or they say other things here than there.
        rows = save_audit_child.Rows(conn, vault_root)
        rules = _Doctored(conn, order, window, rows.manifest, save_audit_child._trail(conn, window))
        for save in window:
            revision = save_audit_child._revision(conn, save)
            if (file := _with_a_page(rules, save, revision)) is not None:
                save = replace(save, path=file.page)  # which is what the rules compare
            said = rules.save(save, revision)
            for reason in said.get("classes", [said.get("unchecked")]):
                count = without.setdefault(save.command, {}).setdefault(reason, {"saves": 0, "first": []})
                count["saves"] += 1
                count["first"] += [[save.token, save.path]] if len(count["first"]) < 5 else []
            if said.get("classes") != []:
                continue
            in_what_it_reads = ((fault.name, judged(rules, save, revision, fault)) for fault in _faults(
                rules, save, revision, *rules._request(save)[1:]))
            for name, outcome in chain(in_what_it_reads, in_the_store(conn, rows, save) if save.is_row else ()):
                count = found.setdefault(save.command, {}).setdefault(name, {"planted": 0, "found": 0, "unjudged": 0, "missed": []})
                count["planted"] += 1
                if outcome != "missed":
                    count[outcome] += 1
                elif len(count["missed"]) < 5:
                    count["missed"].append([save.token, save.path])
    return found, without


def in_the_store(conn: sqlite3.Connection, rows: save_audit_child.Rows, save: save_audit_saves.Save) -> Iterator[tuple[str, str]]:
    """Each fault in what stands beside the values of the row that ``save`` left, and what the check of stored rows makes of it."""
    stored = conn.execute(
        "SELECT i.row_id, i.natural_key, i.governance_json FROM txns AS t JOIN audit_effects AS e USING (txn_id) "
        "JOIN item_rows AS i USING (row_id) WHERE t.transition_id = ? AND i.retracted_txn IS NULL",
        (save.leaf.get("audit_correlation"),)).fetchone()
    if stored is None or rows.save(save)["classes"]:
        return  # a row that was taken back since, or one that is wrong as it stands
    row, name, held = stored
    marks = json.loads(held)
    faults = [("natural key of another row", "natural_key", name, "invented"), ("access mark added", "governance_json", held, json.dumps(
        {**marks, "sensitivity": ["invented", *marks.get("sensitivity", ())]}, ensure_ascii=False, separators=(",", ":"), sort_keys=True))]
    if name is not None:
        faults.append(("natural key lost", "natural_key", name, None))
    faults += [("access mark lost", "governance_json", held, json.dumps(
        {**marks, kind: marks[kind][1:]}, ensure_ascii=False, separators=(",", ":"), sort_keys=True)) for kind in marks if marks[kind]]
    for fault, column, sound, wrong in faults:
        conn.execute(f"UPDATE item_rows SET {column} = ? WHERE row_id = ?", (wrong, row))  # noqa: S608 - a name from above
        said = rows.save(save)
        conn.execute(f"UPDATE item_rows SET {column} = ? WHERE row_id = ?", (sound, row))  # noqa: S608
        yield fault, "found" if said["classes"] else "unjudged" if f"item_rows.{column}" in said["unjudged"] else "missed"


def judged(rules: Any, save: save_audit_saves.Save, revision: int | None, fault: Fault) -> str:
    """What the audit makes of ``save`` with ``fault`` in it."""
    rules.at = rules._committed(save.path, revision)
    rules.fault, rules.revision = fault, revision
    hit = save if fault.originals is None else replace(save, originals=fault.originals)
    hit = hit if fault.wrote is None else replace(hit, wrote=hit.wrote | {fault.wrote}, created=hit.created | {fault.wrote})
    trail = rules._others._trail
    if fault.path is not None:
        hit = replace(hit, path=fault.path, wrote=hit.wrote - {save.path} | {fault.path},
                      created=hit.created - {save.path} | {fault.path},
                      moved=tuple((old, fault.path if new == save.path else new) for old, new in hit.moved))
        # The trail has the page where it stands. As a second new page there it would hide a place that no rule judges.
        rules._others._trail = {**trail, revision: {*trail.get(revision, ())} - {save.path, *save.originals}}
    said = rules.save(hit, revision)
    rules.fault, rules._others._trail = _Doctored.fault, trail
    if said.get("classes"):
        return "found"
    return "unjudged" if {*said.get("unjudged", ())} & {*_UNJUDGED[fault.part]} else "missed"


def _with_a_page(rules: _Doctored, save: save_audit_saves.Save, revision: int | None) -> save_audit_files.File | None:
    """The file that ``save`` placed beside a page. A pack has none, and the rules compare the path of the pack itself."""
    return None if rules._request(save)[0] == asked._EXPORT else rules._files.file_of(save, revision)


def _faults(
    rules: _Doctored, save: save_audit_saves.Save, revision: int | None, args: Mapping[str, Any], earlier: Mapping[str, str],
) -> Iterator[Fault]:
    if save.is_row:
        row = rules._stored_row(save)
        # A row that came back is dated by the values that it had, like one that was changed.
        yield from _of_a_row(row, args, rules._rows.retracted(row) if row.earlier is None else row.before, sorted(rules._names.by_identity))
        return
    other = _another_page(rules, save.leaf.get("old_path") or save.path, revision)
    if args.get("note") and other is not None:
        yield Fault("save of another page", "target", request={"note": other})
    if save.about is not None:
        yield Fault("recap about another page", "text", request={"about": [memory_refs.memory_ref("00000000-0000-4000-8000-000000000000")]})
    before, file = earlier.get(save.path), _with_a_page(rules, save, revision)
    if (text := rules._left(save.path, revision, before)) is not None:
        for name, part, wrong in of_a_text(text, before, _another_page(rules, save.path, revision)):
            yield Fault(name, part, {save.path: wrong})
        if before is None and file is None:
            for name, path in _of_a_place(save.path):
                yield Fault(name, "place", {path: text}, path=path)
    if file is not None:
        yield from _of_a_file(file, text, args)
    if rules._request(save)[0] == asked._EXPORT:
        for name, path in _of_a_place(save.path, ".zip"):
            yield Fault(name.replace("page", "pack"), "place", path=path, originals={path: save.originals[save.path]})
    older = save.leaf.get("old_path")
    if older in earlier and (now := rules._left(older, revision, earlier[older])) is not None:
        yield Fault("replaced note: left as it was", "text", {older: earlier[older]})
        for name, part, wrong in of_a_text(now, now):
            yield Fault(f"replaced note: {name}", part, {older: wrong})
    if (record := rules._classes._read(own := save.leaf.get("pointer_write"))) is not None:
        yield from _of_a_record(own, record)
    yield from _of_other_pages(rules, save, revision, earlier)
    if args.get("links") and (relations := rules._relations_of(revision)):
        yield from of_relations(relations)
    if save.command == "add_observation" and not args.get("links") and (page := _another_page(rules, save.path, revision)):
        yield Fault("relation that nobody asked for", "relation", relations=[("contradicts", page, "")])


def _of_other_pages(
    rules: _Doctored, save: save_audit_saves.Save, revision: int | None, earlier: Mapping[str, str],
) -> Iterator[Fault]:
    """Faults in the page of a source that the save cites, and one page more than the save makes."""
    for path in sorted(earlier.keys() - {save.path, save.leaf.get("old_path")}):
        if rules._others._is_kept_by_the_service(path) or (now := rules._left(path, revision, earlier[path])) is None:
            continue
        yield Fault("other page: left as it was", "other", {path: earlier[path]})
        for name, _part, wrong in of_a_text(now, earlier[path]):
            yield Fault(f"other page: {name}", "other", {path: wrong})
    yield Fault("second new page", "other", wrote=kbdir.managed_join("Notes/Invented page.md"))


def _another_page(rules: _Doctored, own: str | None, revision: int | None) -> str | None:
    """A page that a link of the save can lead to by mistake."""
    if revision is None:
        return None
    return next((path for path in sorted(sum(rules._names._by_stem.values(), []))
                 if path != own and "/_" not in path and rules._names.stood(path, revision)), None)


def _of_a_place(path: str, ending: str = ".md") -> Iterator[tuple[str, str]]:
    folder, _, name = path.rpartition("/")
    stem, at = name.removesuffix(ending), _letter(name.removesuffix(ending), [])
    yield "page in another folder", f"{folder}/Invented/{name}"
    yield "page under a name with a number", f"{folder}/{stem}-7{ending}"
    if at is not None:
        yield "page under another name", f"{folder}/{_other_letter(stem, at)}{ending}"


def _of_a_file(file: save_audit_files.File, text: str | None, args: Mapping[str, Any]) -> Iterator[Fault]:
    """Faults in the ``file`` of a save whose page has the ``text``: its place, its bytes, and the one of the call that it is."""
    yield Fault("file with other bytes", "file", originals={file.path: "0" * 64})
    if args.get("files"):
        yield Fault("file of another upload", "file", request={"files": [{**args["files"][0], "file_id": "invented-upload"}]})
    if text is None:
        return
    for name, path in _of_a_place(file.path, Path(file.path).suffix):
        # The page names its file, so it is right but for the place of both.
        page = file._replace(path=path).page
        named = text.replace(file.path, path).replace(file.path.rpartition("/")[2], path.rpartition("/")[2])
        yield Fault(name.replace("page", "file"), "place", {page: named}, path=page, originals={path: file.sha256})


def _of_a_record(own: str, record: Mapping[str, Any]) -> Iterator[Fault]:
    """Faults in the ``record`` that takes the change of a page's classes back, which has the id ``own``."""
    yield Fault("record lost", "record", records={own: None})
    earlier = (dt.datetime.fromisoformat(record["at"]) - dt.timedelta(days=1)).isoformat()
    for name, part, wrong in (
        ("record with another reason", "record", {"reason": f"{record['reason']}x"}),
        ("record of another page", "record", {"page": kbdir.managed_join("Notes/Invented page.md")}),
        ("record of a change to another text", "record", {"after_hash": "0" * 64}),
        ("record that restores other classes", "record", {
            "spans": [{**span, "before": f"{span['before']}x"} for span in record["spans"]]}),
        ("record without a way back", "record", {"spans": []}),
        ("record of another day", "moment", {"at": earlier}),
    ):
        yield Fault(name, part, records={own: {**record, **wrong}})


def of_relations(relations: list[tuple[str, str, str]]) -> Iterator[Fault]:
    (label, page, unit), *rest = relations
    yield Fault("relations lost", "relation", relations=[])
    yield Fault("relation lost", "relation", relations=rest)
    yield Fault("relation added", "relation", relations=[*relations, (label, f"{page}x", unit)])
    yield Fault("relation of another kind", "relation", relations=[
        ("contradicts" if label == "supports" else "supports", page, unit), *rest])
    yield Fault("relation to another page", "relation", relations=[(label, f"Another/{page}", unit), *rest])
    yield Fault("relation to another unit", "relation", relations=[(label, page, f"{unit}x"), *rest])


def of_a_text(text: str, before: str | None, other: str | None = None) -> Iterator[tuple[str, str, str]]:
    """``text`` with one fault, by its name and the part that it is in. The lines that ``before`` lacks come first.

    ``other`` is a page that a link can lead to by mistake.
    """
    parts = vault.frontmatter_match(text)
    yield "page emptied", "text", ""
    if parts is None:
        yield from _of_a_body("", text, _lines(before or ""), other)
        return
    head = text[:len(text) - len(parts[2])]
    held = vault.frontmatter_match(before) if before is not None else None
    yield from _of_the_marks(text[:parts.start(1)], parts[1], text[parts.end(1):parts.start(2)], parts[2])
    yield from _of_a_header(head, parts[2], before is None, held[1] if held else "")
    yield from _of_a_body(head, parts[2], _lines(held[2] if held else before or ""), other)


def _lines(text: str) -> set[str]:
    return {line.rstrip("\r") for line in text.split("\n")}


def _of_the_marks(opened: str, header: str, closed: str, below: str) -> Iterator[tuple[str, str, str]]:
    """The page with other marks around its header, so that a reader finds another header there or none."""
    end = "\r\n" if closed.endswith("\r\n") else "\n"
    first, last = opened.removesuffix(end), closed.removesuffix(end)
    for name, start, stop in (
        ("end mark of the header lost", opened, end),
        ("end mark of the header in its last entry", opened, closed.removeprefix(end)),
        ("four dashes above the header", f"{first}-{end}", closed), ("four dashes below the header", opened, f"{last}-{end}"),
        ("space after the first mark", f"{first} {end}", closed), ("space after the end mark", opened, f"{last} {end}"),
        ("blank line above the header", f"{end}{opened}", closed), ("byte order mark above the header", f"\ufeff{opened}", closed),
        ("first mark of the header lost", "", closed),
    ):
        yield name, "text", f"{start}{header}{stop}{below}"


def _of_a_moment(entry: str, key: str, before: str) -> Iterator[tuple[str, str, str]]:
    """The entry ``key`` with a moment that its save cannot have had."""
    yield "header moment of another form", "header", f"{key}: yesterday"
    if (found := re.search(r"\d{4}-\d\d-\d\d", entry)) is None:
        return
    yield "header moment in month 13", "header", f"{entry[:found.start()]}{found[0][:5]}13{found[0][7:]}{entry[found.end():]}"
    earlier = (dt.date.fromisoformat(found[0]) - dt.timedelta(days=3)).isoformat()
    yield "header moment of an earlier day", "header", entry.replace(found[0], earlier)
    # One that is less than a day older can be right by some clock, and the audit then says so or cannot know.
    if (held := re.search(rf"^{key}: .*$", before, re.MULTILINE)) and held[0] != entry and earlier > held[0]:
        yield "header moment not renewed", "moment", held[0]


def _of_a_header(head: str, below: str, is_new: bool, before: str) -> Iterator[tuple[str, str, str]]:
    first, *rows, last, end = head.split("\n")
    starts = [at for at, line in enumerate(rows) if line[:1] not in (" ", "-", "#", "")]
    entries = [rows[at:until] for at, until in zip(starts, [*starts[1:], len(rows)], strict=True)]

    def but(*instead: list[str]) -> str:
        return "\n".join([first, *rows[:starts[0]], *(line for entry in instead for line in entry), last, end]) + below

    yield "header entry added", "header", but(*entries, ["invented_entry: 1"])
    if len(entries) > 1:  # one entry alone has no other order
        yield "header entries moved", "header", but(entries[-1], *entries[:-1])
    yield "blank line below the header", "text", head + ("\n" + below if not below.startswith("\n") else below[1:])
    for number, entry in enumerate(entries):
        others, key = (entries[:number], entries[number + 1:]), entry[0].partition(":")[0]
        part = _PARTS.get(key, "header")

        def with_entry(*instead: list[str], others=others) -> str:
            return but(*others[0], *instead, *others[1])

        yield "header entry lost", part, with_entry()
        yield "header entry twice", "header", with_entry(entry, entry)
        value = "\n".join(entry)
        if len(entry) > 1 and entry[-1].lstrip().startswith("- "):
            yield "header list shorter", "header", with_entry(entry[:-1])
        elif (item := re.search(r",[^,\]]*\]$", value)) is not None:
            yield "header list shorter", "header", with_entry([f"{value[:item.start()]}]"])
        if key in _MOMENTS:
            for name, part, wrong in _of_a_moment(value, key, before):
                yield name, part, with_entry([wrong])
        elif key in _IDENTITIES and is_new:  # an identity is drawn at random
            yield "header identity of another form", "header", with_entry([f"{key}: invented"])
        elif (at := _letter(value[len(key) + 1:], [])) is not None:
            yield "header value changed", part, with_entry(_other_letter(value, len(key) + 1 + at).split("\n"))
        if kbdir.managed_join("") and (link := _LINK.search(value)) and "/" in link[1]:
            # Python names a page of such a vault by its path in each header.
            yield "header link by a short name", "header", with_entry([f"{value[:link.start(1)]}{link[1].rpartition('/')[2]}{value[link.end(1):]}"])
        if key == "type":
            yield "type in another spelling", "header", with_entry([f"type:{value.removeprefix('type:').upper()}"])
        elif key == "episode" and (known := episode_capture.EPISODE_KEY_RE.search(value.partition(": ")[2])):
            first = "0" if known[0][3] != "0" else "1"
            yield "recap under another key", "header", with_entry([f"episode: ep-{first}{known[0][4:]}"])


def _of_a_body(head: str, body: str, kept: set[str], other: str | None) -> Iterator[tuple[str, str, str]]:
    ending = "\r\n" if "\r\n" in body else "\n"
    lines = body.split(ending)
    filled = [number for number, line in enumerate(lines) if line.strip()]
    new = [number for number in filled if lines[number] not in kept]
    rewritable = vault.rewritable_link_ranges(body)
    names = [found[1] for line in lines if (found := _NAME.search(line))]

    def but(number: int, *instead: str) -> str:
        return head + ending.join([*lines[:number], *instead, *lines[number + 1:]])

    if body.endswith(ending):
        yield "last line end lost", "text", head + body[:-len(ending)]
        yield "blank line at the end", "text", head + body + ending
    for number in sorted(filled, key=lambda at: min((abs(at - each) for each in new), default=0))[:_LINES]:
        line, is_new = lines[number], number in new
        yield "line lost", "text", but(number)
        yield "line twice", "text", but(number, line, line)
        yield "line added", "text", but(number, line, "An invented line that nobody asked for.")
        yield "blank line added", "text", but(number, line, "", "") if number + 1 < len(lines) and not lines[number + 1] else but(
            number, line, "")
        yield "space at the end", "text", but(number, f"{line} ")
        if " " in line.strip():
            at = line.index(" ", len(line) - len(line.lstrip()))
            yield "space doubled", "text", but(number, f"{line[:at]} {line[at:]}")
        row = line.partition(":")[0] if line.startswith("- ") and ": " in line else ""
        part = {"- id": "name", "- verdict": "verdict"}.get(row, "kind" if is_new and line.startswith("##") else "text")
        links = [match.span() for match in _LINK.finditer(line)]
        if (at := _letter(line, [*links, *([(named.start(), len(line))] if row != "- id" and (named := _NAME.search(line)) else [])])) is not None:
            yield "word changed", part if is_new else "text", but(number, _other_letter(line, at))
        if is_new:
            for name, part, wrong in (*_of_a_unit(line, names), *_of_links(
                    line, sum(len(each) + len(ending) for each in lines[:number]), rewritable, other)):
                yield name, part, but(number, wrong)
        tags = [match.span() for match in _TAG.finditer(line) if not any(a < match.end() and match.start() < b for a, b in links)]
        if tags:
            yield "tag lost", "text", but(number, line[:tags[-1][0]] + line[tags[-1][1]:])
        elif line.startswith("- tags: "):
            yield "tag lost", "text", but(number, *filter(None, [line.rpartition(", ")[0]]))
        following = next((each for each in filled if each > number), None)
        if following is None:
            continue
        if following > number + 1:
            yield "blank line lost", "text", but(number + 1)
        if line != lines[following]:
            moved = list(lines)
            moved[number], moved[following] = moved[following], moved[number]
            is_link = _LINK.sub("", line) == _LINK.sub("", lines[following])
            yield "line moved", "link" if is_link else "text", head + ending.join(moved)


def _of_a_unit(line: str, names: list[str]) -> Iterator[tuple[str, str, str]]:
    """``line``, which can be one of a unit, with another name, kind, category or verdict."""
    if named := _NAME.search(line):
        start, name = line[:named.start(1)], named[1]
        yield "name of another form", "name", f"{start}{name[:-1]}{'x' if name[-1] != 'x' else 'y'}"
        yield "name with a number", "name", f"{start}{name}-2"
        yield "name with an invented end", "name", f"{start}{name}-invented"
        yield from (("name of another unit", "text", start + other) for other in dict.fromkeys(names) if other != name)
        yield "name lost", "text", line[:named.start()] or "-"
    if heading := _HEADING.match(line):
        kinds = {key: key for key, kind in semantic_kinds.pack().items() if not kind.compact}
        if (kind := {**semantic_kinds.heading_aliases(), **kinds}.get(heading[1].casefold().replace(" ", "_"))) is not None:
            yield from (("kind of another unit", "kind", f"{line[:heading.start(1)]}{other.replace('_', ' ').capitalize()}")
                        for other in kinds if other != kind)
        yield "heading of another level", "text", f"#{line}"
    if category := _CATEGORY.match(line):
        start, end = category.span(category.lastindex)
        yield "category changed", "text", f"{line[:start]}{'risk' if line[start:end] != 'risk' else 'finding'}{line[end:]}"
    if line.startswith("- verdict: "):
        shipped = semantic_language_registry.core_registry().label_keys(semantic_labels.VERDICTS)
        yield from (("verdict of another meaning", "verdict", f"- verdict: {other}") for other in shipped if line != f"- verdict: {other}")


def _of_links(line: str, start: int, rewritable: list[tuple[int, int]], other: str | None) -> Iterator[tuple[str, str, str]]:
    """``line``, which begins at ``start``, with one of its links in another form."""
    for link in _LINK.finditer(line):
        target, anchor, words = (part or "" for part in link.groups())
        # A writer gives a link the path of its page, but not one in code or without a target.
        part = "link" if target and (start + link.start(), start + link.end()) in rewritable else "text"

        def with_link(instead: str, link=link) -> str:
            return line[:link.start()] + instead + line[link.end():]

        yield "link to no page", part, with_link(f"[[Another/{target}x{anchor}{words}]]")
        if other is not None and other.removesuffix(".md").rpartition("/")[2] != target.removesuffix(".md").rpartition("/")[2]:
            yield "link to another page", part, with_link(f"[[{other.removesuffix('.md')}{anchor}{words}]]")
        if "/" in target and kbdir.managed_join(""):  # in a root vault the short name is the one that Python writes
            yield "link by a short name", part, with_link(f"[[{target.rpartition('/')[2]}{anchor}{words}]]")
        yield "link without its brackets", "text", with_link(link[0][2:-2])
        if target:
            yield "link emptied", "text", with_link(f"[[{anchor}{words}]]")
        yield "words of a link changed", "text", with_link(f"[[{target}{anchor}{f'{words}x' if words else '|x'}]]")
        if words:
            yield "words of a link lost", "text", with_link(f"[[{target}{anchor}]]")
        yield "part of a linked page changed", "text", with_link(f"[[{target}{f'{anchor}x' if anchor else '#x'}{words}]]")


def _letter(line: str, hidden: list[tuple[int, int]]) -> int | None:
    """The place of a letter in the middle of ``line``, outside the ``hidden`` ranges."""
    letters = [at for at, letter in enumerate(line) if letter.isalnum() and not any(start <= at < stop for start, stop in hidden)]
    return letters[len(letters) // 2] if letters else None


def _other_letter(line: str, at: int) -> str:
    return f"{line[:at]}{'x' if line[at] != 'x' else 'y'}{line[at + 1:]}"


def _of_a_row(row: Any, args: Mapping[str, Any], before: Mapping[str, Any], identities: list[str]) -> Iterator[Fault]:
    values, body, named = row.values, row.body, save_audit_row.wanted(args, row.manifest, row.earlier is None).keys()
    # An identity that no collection has, and an id that no row has.
    yield Fault("row in another collection", "target", request={"collection": "00000000-0000-4000-8000-000000000000"})
    if name := next((name for name in ("record", "plan_item") if args.get(name)), None):
        yield Fault("save of another row", "target", request={name: page_ids.part_id("another row", "")})
    if row.earlier is None and row.version > 1:
        yield Fault("row that stood", "target", stood=True)
    # Python draws the key of a row whose natural one lacks a part.
    if row.earlier is None and all(values.get(name) is not None for name in row.manifest.schema.natural_key):
        yield Fault("row under another key", "target", key="00000000-0000-4000-8000-000000000000")
    for name, value in values.items():
        if value is None:
            continue
        kind = "value" if name in named else "other value"
        yield Fault(f"{kind} lost", "text", row=({**values, name: None}, body))
        part = "link" if isinstance(value, str) and ("[[" in value or "://" in value) else "text"
        if isinstance(value, bool | int | float | str):
            other = not value if isinstance(value, bool) else f"{value}x" if isinstance(value, str) else value + 1
            yield Fault(f"{kind} changed", part, row=({**values, name: other}, body))
        elif isinstance(value, list) and value:
            yield Fault(f"{kind} shorter", "text", row=({**values, name: value[:-1]}, body))
        # A link stands in a value as the reference of its page.
        linked = value[-1] if isinstance(value, list) and value else value
        if (identity := memory_refs.canonical_id(linked)) is not None and (other := next(
                (each for each in identities if each != identity), None)) is not None:
            elsewhere = linked.replace(identity, other)
            yield Fault(f"{kind} names another page", "link", row=(
                {**values, name: [*value[:-1], elsewhere] if isinstance(value, list) else elsewhere}, body))
    if (name := next((name for name in row.manifest.schema.fields if name not in named and values.get(name) is None), None)) is not None:
        yield Fault("value that nobody asked for", "text", row=({**values, name: "x"}, body))
    # A day before the vault had any row. Python dates a change alone.
    if row.manifest.semantic_profile == "records" and any(
            values.get(name) is not None and values.get(name) != before.get(name) for name in named):
        yield Fault("values of another day", "time", request={"effective_at": "2000-01-01"})
    yield Fault("text changed", "text", row=(values, f"{body}x"))
    if row.declared:
        before, (now, marks) = row.declared[0], row.declared[-1]
        yield Fault("new field of the collection lost", "text", declared=(before, before))
        yield Fault("new field of the collection changed", "text", declared=(before, (f"{now}x", marks)))
        yield Fault("access marks of the collection lost", "text", declared=(before, (now, "{}")))

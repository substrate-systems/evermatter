"""Saved SQL views: a manifest's `views.<name>` entries that hold a governed SQL statement.

A SQL view is ``{sql, description, reads}``. ``reads`` maps each collection id the statement read, when it was
saved, to the SQL columns it read there, through every saved view it reads, and each of those saved views, as
``<view>@ref:<collection id>``, to no columns. Manifest load checks only that shape, so it needs no SQL worker; what
it names is checked against the manifests that hold it when a revise would remove it and when the view runs.
`governed_sql` resolves and compiles a view; this module owns its stored form and what a column of it rests on.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType
from typing import Any

from . import sql_policy

#: The longest view name, in characters: a view name is an identifier.
NAME_CHARACTERS = 64
#: The keys of a SQL view, and only those.
# nosemgrep: ep-word-set -- the keys a saved SQL view entry declares in its manifest schema, a closed set.
KEYS = frozenset({"sql", "description", "reads"})
#: How governed SQL names the derived columns of a field: a single reference's target key and a datetime's day.
#: One statement of the naming, which the catalogue writes and a stored read set is read back with.
REF_SUFFIX = "__ref"
DAY_SUFFIX = "__day"
#: Governed SQL renames columns whose names match ignoring case to ``<name>#<position>``.
COLLISION_MARK = "#"
#: Between a view's name and its host collection's title or alias in a relation name.
HOST_MARK = "@"
#: At most this many views ride one recall entry; the entry counts the rest, and inspect lists them all. The bound
#: keeps the entry's smallest view form (`recalled_forms`) small enough to fit beside the rows more often.
RECALLED_VIEWS = 5
#: A recalled view's description is cut to this many characters, since the manifest bounds it by nothing.
RECALLED_DESCRIPTION_CHARS = 200
#: The views that records.save_view compiled and is writing now, as (host collection id, name) to their sql and read
#: set. A ContextVar, so the store thread that runs the save's revise reads it (`runtime._Call` copies the context).
_SAVING: ContextVar[Mapping[tuple[str, str], tuple]] = ContextVar("sql_views_saving", default=MappingProxyType({}))


def is_sql_view(definition: object) -> bool:
    """Whether a `views` entry is a SQL view: a JSON view never holds ``sql``."""
    return isinstance(definition, Mapping) and "sql" in definition


def without_sql_views(front: Mapping[str, Any]) -> dict[str, Any]:
    """The manifest frontmatter ``front`` without its saved SQL views, for a copy that leaves the store: a statement
    and its read set can name what a collection outside the copy holds, and no copy installs one (`require_saved`)."""
    views = front.get("views")
    if not isinstance(views, Mapping) or not any(is_sql_view(entry) for entry in views.values()):
        return dict(front)
    kept = {name: entry for name, entry in views.items() if not is_sql_view(entry)}
    return {key: kept if key == "views" else value for key, value in front.items() if key != "views" or kept}


def valid_name(name: object) -> bool:
    return type(name) is str and name.isidentifier() and len(name) <= NAME_CHARACTERS


def name_like(written: object) -> str:
    """A valid view name made from ``written``, for a refusal's example: each run of characters a name cannot hold
    becomes one underscore, so ``roast yield`` gives ``roast_yield``."""
    words = "".join(character if f"_{character}".isidentifier() else " " for character in str(written)).split()
    made = "_".join(words)[:NAME_CHARACTERS].rstrip("_")
    if made[:1].isdigit():
        made = f"v_{made}"[:NAME_CHARACTERS]
    return made if valid_name(made) else "view_name"


def relation(name: str, collection_id: str) -> str:
    """The relation name that reads the view ``name`` of the collection ``collection_id`` in any statement."""
    return f"{name}{HOST_MARK}ref:{collection_id}"


def read_key(key: object) -> tuple[str, str | None] | None:
    """What a key of a view's ``reads`` names: ``(collection id, None)`` for a collection, ``(host collection id,
    view name)`` for a saved view, or None for any other key. A collection id is a UUID, so it never holds the mark."""
    from .. import memory_refs

    if type(key) is not str:
        return None
    view, mark, host = key.partition(HOST_MARK)
    if not mark:
        return (key, None) if memory_refs.normalize_id(key) == key else None
    cid = host.removeprefix("ref:")
    if host.startswith("ref:") and valid_name(view) and memory_refs.normalize_id(cid) == cid:
        return cid, view
    return None


def collections_read(view: Mapping[str, Any]) -> tuple[str, ...]:
    """Each collection a view's ``reads`` names, as a collection or as the host of a saved view, once each."""
    return tuple(dict.fromkeys(read_key(key)[0] for key in view["reads"]))


def parse(name: object, definition: object) -> Mapping[str, Any]:
    """A SQL view's stored form, checked for shape only, or a CollectionError naming what is wrong."""
    from ..structured_collections import CollectionError

    def invalid(reason: str) -> CollectionError:
        return CollectionError("INVALID_SAVED_VIEW", reason)

    if not valid_name(name):
        raise invalid(f"a saved SQL view's name is an identifier of at most {NAME_CHARACTERS} characters")
    if not isinstance(definition, Mapping) or set(definition) != KEYS:
        raise invalid("a saved SQL view holds exactly sql, description and reads")
    sql, description, reads = definition["sql"], definition["description"], definition["reads"]
    if (not isinstance(sql, str) or not sql.strip()
            or len(sql.encode("utf-8", "surrogatepass")) > sql_policy.STATEMENT_BYTES):
        raise invalid(f"a saved SQL view's sql is one statement of at most {sql_policy.STATEMENT_BYTES} bytes")
    if not isinstance(description, str):
        raise invalid("a saved SQL view's description is text")
    if not isinstance(reads, Mapping) or not all(
            (named_key := read_key(key)) is not None
            and isinstance(columns, list | tuple) and all(type(column) is str and column for column in columns)
            and not (named_key[1] is not None and columns)
            for key, columns in reads.items()):
        raise invalid("a saved SQL view's reads maps each collection id to the column names it reads, and each "
                      "saved view it reads, as <view>@ref:<collection id>, to no columns")
    return MappingProxyType({"sql": sql, "description": description,
                             "reads": MappingProxyType({cid: tuple(columns) for cid, columns in reads.items()})})


@contextmanager
def saving(collection_id: str, views: Mapping[str, Mapping[str, Any]]):
    """Let the writes inside this block store each of ``views`` on the collection ``collection_id``: records.save_view,
    once it compiled the statement and computed what it reads."""
    granted = {**_SAVING.get(), **{(collection_id, name): _statement(view) for name, view in views.items()}}
    token = _SAVING.set(MappingProxyType(granted))
    try:
        yield
    finally:
        _SAVING.reset(token)


def require_saved(collection_id: str | None, current: object, proposed: object) -> None:
    """Refuse a write of the ``views`` mapping ``proposed`` over the stored ``current`` that adds a SQL view, or changes
    the sql or reads of one, other than as records.save_view writes it (`saving`).

    A read set decides who sees a statement and what goes stale, so only the save that compiled the statement writes
    one. Every other write may keep a view as stored, change its description or remove it. Both mappings may be raw
    frontmatter or a parsed manifest's ``sql_views``."""
    current = current if isinstance(current, Mapping) else {}
    granted = _SAVING.get()
    for name, entry in (proposed.items() if isinstance(proposed, Mapping) else ()):
        if not is_sql_view(entry):
            continue
        sent = _statement(entry)
        if is_sql_view(current.get(name)) and _statement(current[name]) == sent:
            continue
        if collection_id is not None and granted.get((collection_id, name)) == sent:
            continue
        raise _unsaved(name)


def _statement(entry: Mapping[str, Any]) -> tuple:
    """What `require_saved` compares of a SQL view: its sql and its read set, each column list as a list."""
    reads = entry.get("reads")
    if isinstance(reads, Mapping):
        reads = {key: list(columns) if isinstance(columns, list | tuple) else columns for key, columns in reads.items()}
    return entry.get("sql"), reads


def _unsaved(name: str):
    from ..structured_collections import CollectionError

    return CollectionError(
        "INVALID_SAVED_VIEW",
        f"only records.save_view writes a saved SQL view's sql and reads, and this write adds views.{name} or changes "
        "its sql or reads",
        {"field": f"views.{name}", "expected": "each saved SQL view kept with the sql and reads stored for it",
         "remediation": f"Save the view with records.save_view, which compiles its statement and records what it reads. "
                        f"In this write, keep views.{name} as stored or remove it."})


def stored(view: Mapping[str, Any]) -> dict[str, Any]:
    """A view as the manifest writes it."""
    return {"sql": view["sql"], "description": view["description"],
            "reads": {cid: list(columns) for cid, columns in view["reads"].items()}}


def basis(column: str, manifest) -> tuple | None:
    """What the governed SQL column ``column`` of ``manifest``'s relation rests on, or None when nothing declares it.

    The same column name over a different basis is a retyped column: a value of another type, or a reference
    into another collection.
    """
    found = _basis(column, manifest)
    if found is None:
        stem, mark, position = column.rpartition(COLLISION_MARK)
        if mark and stem and position.isdigit():
            found = _basis(stem, manifest)
    return found


def _basis(column: str, manifest) -> tuple | None:
    from .. import structured_collections as collections

    fields = manifest.schema.fields
    if column == "item_key":
        return ("item_key",)
    spec = fields.get(column)
    if spec is not None:
        return ("value", spec.type)
    if column.endswith(REF_SUFFIX):
        field = column[:-len(REF_SUFFIX)]
        for reference in collections.declared_references(manifest.schema):
            if not reference.many and len(reference.path) == 1 and reference.path[0] == field:
                return ("ref", reference.collection)
    if column.endswith(DAY_SUFFIX):
        spec = fields.get(column[:-len(DAY_SUFFIX)])
        if spec is not None and spec.type == "datetime":
            return ("day",)
    head, *path = column.split(".")
    spec = fields.get(head)
    for part in path:
        spec = (getattr(spec, "properties", None) or {}).get(part) if spec is not None else None
    return ("member", spec.type) if path and spec is not None else None


def lost_reads(view: Mapping[str, Any], exists, stored) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    """What the read set of ``view`` names that the store no longer holds: the ids of the collections gone, and, by
    collection id, the columns and the saved views (as read-set keys) gone from it. ``exists(cid)`` says whether the
    store holds the collection, and ``stored(cid)`` gives its manifest, or None when nothing can be decided for it."""
    deleted: dict[str, None] = {}
    lost: dict[str, list[str]] = {}
    lost_views: dict[str, list[str]] = {}
    for key, columns in view["reads"].items():
        cid, name = read_key(key)
        if not exists(cid):
            deleted[cid] = None
            continue
        manifest = stored(cid)
        if manifest is None:
            continue
        if name is not None:
            if named(manifest, name) is None:
                lost_views.setdefault(cid, []).append(key)
            continue
        gone = [column for column in columns if basis(column, manifest) is None]
        if gone:
            lost[cid] = gone
    return list(deleted), lost, lost_views


def require_reads_kept(current, proposed, withheld=lambda name: False) -> None:
    """Refuse a revise that removes or retypes a column, or removes a SQL view, of the collection that one of its own
    SQL views reads. A view of another collection that reads it goes stale instead: its reads name what it lost.

    When a reading view is one whose statement is withheld from the writer (``withheld``, as `withheld_views` decides
    it), the refusal names neither that view nor what it reads: only that a view the writer cannot read depends on the
    change."""
    from ..structured_collections import CollectionError

    cid = proposed.collection_id
    held: dict[str, list[str]] = {}
    nested: dict[str, list[str]] = {}
    for name, view in proposed.sql_views.items():
        for column in view["reads"].get(cid, ()):
            before = basis(column, current)
            if before is not None and basis(column, proposed) != before:
                held.setdefault(column, []).append(name)
        for key in view["reads"]:
            host, read = read_key(key)
            if host == cid and read is not None and named(current, read) is not None and named(proposed, read) is None:
                nested.setdefault(named(current, read), []).append(name)
    if held and any(withheld(name) for names in held.values() for name in names):
        raise _hidden_dependant()
    if held:
        column, views = next(iter(held.items()))
        readers = ", ".join(sorted({name for names in held.values() for name in names}))
        raise CollectionError(
            "SAVED_VIEW_IN_USE",
            f"the saved view {readers} reads the column {column}, which this revise removes or retypes; remove the "
            "view, or save it again without that column, in the same revise",
            {"field": f"item_schema.fields.{column}", "views": sorted(set(views)), "columns": sorted(held),
             "expected": "every column a saved SQL view of this collection reads, with its type",
             "example": f"keep {column}, or drop views.{views[0]} in the same revise"},
        )
    if nested and any(withheld(name) for names in nested.values() for name in names):
        raise _hidden_dependant()
    if nested:
        read, views = next(iter(nested.items()))
        raise CollectionError(
            "SAVED_VIEW_IN_USE",
            f"the saved view {', '.join(sorted(views))} reads the saved view {read}, which this revise removes; remove "
            "the view that reads it too, or save that view again without it, in the same revise",
            {"field": f"views.{read}", "views": sorted(views), "expected": "every saved view that another saved view "
             "of this collection reads", "example": f"keep views.{read}, or drop views.{views[0]} in the same revise"},
        )


def _hidden_dependant():
    """The `require_reads_kept` refusal for a writer that cannot read the dependent view's statement. That some view
    depends on the change is told, as a database refuses a column drop under a dependent view; which one is not."""
    from ..structured_collections import CollectionError

    return CollectionError(
        "SAVED_VIEW_IN_USE",
        "a saved view of this collection that you cannot read depends on a field or saved view this revise removes or "
        "retypes",
        {"expected": "every field and saved view that a saved view of this collection reads, kept with its type",
         "remediation": "Keep the fields and saved views this revise removes or retypes, or ask the collection's owner "
                        "to change the saved view that reads them."},
    )


def withheld_views(root, operation, current):
    """``withheld(name)``: whether the statement of the SQL view ``name`` of ``current`` is withheld from the writer, as
    inspect decides it (`_statement_shown`). A name that ``current`` does not hold is the writer's own new view. The
    policy is read when first asked, so a revise that touches no view reads none."""
    from ..governance.principal import effective_principal

    decided: list = []

    def withheld(name: str) -> bool:
        if name not in current.sql_views:
            return False
        if not decided:
            decided.append(_statement_shown(root, operation, effective_principal()))
        return not decided[0](current.collection_id, current.sql_views[name])

    return withheld


def draft_save(writer, *, collection: str, name: str, sql: str, description: str, production: bool) -> dict:
    """The revise that saves the SQL view ``name`` on ``collection``: the manifest text with the view, its guards
    read now, and the view as the reply names it. Nothing is written; the caller sends the ordinary revise.

    A name that another view already holds is replaced only when that view is a SQL view whose statement the saver
    sees, as inspect shows it, and that it can run or sees as stale; otherwise the save gets the reply for a held
    name, which names nothing in the view. A revise refuses the same replacement (`kept_text`).
    """
    from .. import automatic_collection
    from ..structured_collections import CollectionError
    from . import governed_sql
    from .errors import QueryError

    current, text = writer.manifest_text(collection)
    cid = current.collection_id
    stored_name, replaced = name, False
    held = [key for key in (*current.views, *current.sql_views) if key.casefold() == name.casefold()]
    if held:
        if (held[0] not in current.sql_views or not _seen_by_saver(writer, current, held[0])
                or not _runs_for_saver(writer, relation(held[0], cid), production)):
            raise CollectionError(
                "SAVED_VIEW_NAME_TAKEN", f"another saved view of this collection holds the name {name}",
                {"field": "name", "expected": "a name that no other saved view of this collection holds",
                 "remediation": "Save the view under another name."})
        # SQL reads a name without its case, so a save in another case replaces the view under its stored name.
        stored_name, replaced = held[0], True
    composed = governed_sql.compose_view(writer, collection_id=cid, name=stored_name, sql=sql, production=production)
    if composed["titled"]:
        # Quoted, as the statement must write it: SQLite reads an unquoted alias's `:<id>` as a parameter.
        titles = ", ".join(f'{title} as "{alias}"' for title, alias in composed["titled"].items())
        raise CollectionError(
            "INVALID_SAVED_VIEW", "a saved view names each relation by its ref: alias, never by its title",
            {"field": "sql", "titles": dict(composed["titled"]),
             "expected": 'every relation named as "ref:<collection id>", and every view as "<view>@ref:<collection id>"',
             "remediation": f"Name {titles}, then save the view again."})
    view = {"sql": sql, "description": description, "reads": composed["reads"]}
    try:
        # `views` is written again as one JSON mapping, every other byte of the manifest kept.
        revised = automatic_collection.with_entry(text, "views", stored_name, view, "the saved view")
    except (CollectionError, TypeError, ValueError) as unwritable:
        raise CollectionError(
            "INVALID_SAVED_VIEW", "this collection's saved views cannot be written again in place",
            {"field": "views", "remediation": f"Add views.{stored_name} with sql, description and reads in a revise "
                                              "of the collection's manifest."}) from unwritable
    with saving(cid, {stored_name: view}):
        guards = writer.validate_revision(cid, manifest_text=revised)["lifecycle_guards"]
    if guards["expected_manifest_hash"] != current.manifest_version.hash:
        raise QueryError("QUERY_BUSY", "the collection changed while the view was compiled",
                         repair="Save the view again.")
    return {"collection": cid, "manifest_text": revised, **guards, "saved": view,
            "view": {"name": stored_name, "relation": relation(stored_name, cid), "reads": composed["reads"],
                     "columns": composed["columns"], "replaced": replaced}}


def _seen_by_saver(writer, manifest, name: str) -> bool:
    """Whether the saver sees the statement of the SQL view ``name`` of ``manifest``, as inspect shows it."""
    from ..governance.principal import effective_principal

    with writer.read_snapshot():
        shown = _statement_shown(writer.root, writer._operation, effective_principal())
        return shown(manifest.collection_id, manifest.sql_views[name])


def _runs_for_saver(writer, name: str, production: bool) -> bool:
    """Whether the saved view ``name`` compiles for the caller, or is stale to it."""
    from . import governed_sql
    from .route import Refusal

    try:
        governed_sql.run(writer, {"version": 1, "sql": f"SELECT * FROM {sql_policy.quote(name)}", "mode": "compose"},
                         production=production)
    except Refusal as refusal:
        return refusal.finding.code == "SAVED_VIEW_STALE"
    return True


def named(manifest, name: object) -> str | None:
    """The stored name of the SQL view of ``manifest`` that ``name`` names, as SQL reads a name, or None."""
    if type(name) is not str:
        return None
    found = [key for key in manifest.sql_views if key.casefold() == name.casefold()]
    return found[0] if len(found) == 1 else None


def run_named(writer, collection_id: str, name: str, args, *, production: bool) -> dict:
    """`query_records` with `options.view` naming a SQL view: the reply of ``SELECT * FROM "<name>@ref:<id>"``, a page
    of at most ``limit`` rows, with a ``continuation`` when more follow.

    A view this caller cannot run gets the reply for a view that does not exist, as a JSON view's name does.
    """
    from .. import record_formats
    from ..structured_collections import CollectionError, saved_view_not_found
    from . import governed_sql

    extras = sorted(set(args) - {"collection", "view", "limit", "continuation"})
    if extras:
        raise CollectionError("QUERY_ARGUMENT_CONFLICT", "a saved SQL view takes only limit and continuation beside it: "
                              f"remove {', '.join(extras)}, or select from the view in a SQL statement")
    statement = f"SELECT * FROM {sql_policy.quote(relation(name, collection_id))}"
    limit, after = args.get("limit"), args.get("continuation")
    # The largest page a structured query takes too; a larger number would reach SQLite as a malformed LIMIT.
    if limit is not None and (type(limit) is not int or not 1 <= limit <= governed_sql.ROW_CAP):
        raise CollectionError("INVALID_RECORD_QUERY", f"limit is a whole number of rows, from 1 to {governed_sql.ROW_CAP}; "
                              "read past it a page at a time with continuation")
    limit = governed_sql.ROW_CAP if limit is None else limit
    fingerprint = f"sql-view:{name}"
    offset, snapshot = (0, None) if after is None else record_formats.resume_point(
        after, collection_id=collection_id, fingerprint=fingerprint)
    # One row past the page tells whether another page follows. A view without ORDER BY pages in the order its
    # relations are copied, which is the same for the same rows.
    paged = f"{statement} LIMIT {limit + 1} OFFSET {offset}"
    try:
        reply = governed_sql.run(writer, {"version": 1, "sql": paged}, production=production, paged=True)
    except governed_sql.UnknownView as unknown:
        raise saved_view_not_found() from unknown
    state = reply.pop("read_state")
    if snapshot is not None and snapshot != state:
        # An offset over rows that moved would skip or repeat a row, and the page would still look whole.
        raise CollectionError("STALE_RECORD_SNAPSHOT", "a collection the view reads changed after the first page; "
                              "run the view again from its first page")
    rows = reply["rows"][:limit]
    more = reply["has_more"] or len(reply["rows"]) > limit
    reply = {**reply, "rows": rows, "returned": len(rows), "has_more": more}
    if more:
        reply["continuation"] = record_formats.mint_flat_continuation(collection_id, state, fingerprint, offset + len(rows))
    return reply


def inspection(root, operation, manifest) -> list[dict[str, Any]]:
    """The SQL views of ``manifest`` as inspect lists them to a reader of its manifest.

    Every entry names the view, the relation that selects it and its description; ``sql`` and ``reads`` come only as
    `_statement_shown` allows them.
    """
    from ..governance.principal import effective_principal

    if not manifest.sql_views:
        return []
    shown = _statement_shown(root, operation, effective_principal())
    entries = []
    for name, view in manifest.sql_views.items():
        entry = {"name": name, "relation": relation(name, manifest.collection_id), "description": view["description"]}
        if shown(manifest.collection_id, view):
            entry.update(stored(view))
        entries.append(entry)
    return entries


def recalled(root, operation, manifest) -> tuple[tuple[str, str], ...]:
    """The SQL views of ``manifest`` that recall names to this caller beside its rows, as (name, description).

    Only while the SQL mode runs, and only a view whose statement `_statement_shown` shows the caller: that caller can
    run it, while a view it cannot run answers as one that does not exist, so recall never names one. Nor does it name
    a stale view (`_runs_on`): its run is refused, and recall offers only a figure the agent can get.
    """
    from ..governance.principal import effective_principal
    from . import governed_sql

    if not manifest.sql_views or governed_sql.availability_error() is not None:
        return ()
    shown = _statement_shown(root, operation, effective_principal())
    runs = _runs_on(operation, manifest)
    return tuple((name, view["description"]) for name, view in manifest.sql_views.items()
                 if shown(manifest.collection_id, view) and runs(view))


def _runs_on(operation, host):
    """``runs(view)``: whether the store still holds every collection, column and saved view that the read set of
    ``view``, a SQL view of ``host``, names (`lost_reads`). A collection whose manifest the read ``operation`` cannot
    read counts as gone, since the view cannot run on it either. Each manifest is read once per call."""
    from ..structured_collections import CollectionError
    from .errors import QueryError

    manifests = {host.collection_id: host}

    def stored(cid: str):
        if cid not in manifests:
            try:
                manifests[cid] = operation.field_manifest(cid) if operation is not None else None
            except (CollectionError, QueryError, ValueError):
                manifests[cid] = None
        return manifests[cid]

    def runs(view: Mapping[str, Any]) -> bool:
        exists = (lambda cid: True) if operation is None else (lambda cid: stored(cid) is not None)
        return not any(lost_reads(view, exists, stored))

    return runs


def recalled_members(views: tuple[tuple[str, str], ...], collection: str) -> tuple[str, dict[str, Any]]:
    """The sentence and the members that a recall entry carries for ``views`` (`recalled`) of the collection that the
    selector ``collection`` names: each view with its description and the call that runs it, and a count of the rest.

    The sentence tells the agent to run a view rather than compute its figure again, the way a later session that
    held only the rows did.
    """
    from .. import capabilities
    from ..working_set_state import without_open_link

    if not views:
        return "", {}
    listed = []
    for name, description in views[:RECALLED_VIEWS]:
        if len(description) > RECALLED_DESCRIPTION_CHARS:
            description = without_open_link(description[:RECALLED_DESCRIPTION_CHARS - 1]).rstrip() + "…"
        listed.append({"name": name, "description": description, "call": capabilities.active_call_text(
            "record_memory", {"action": "query", "collection": collection, "view": name})})
    left = len(views) - len(listed)
    members = {"views": listed, **({"views_left": left} if left else {})}
    return recalled_sentence(members), members


def recalled_sentence(members: Mapping[str, Any]) -> str:
    """The sentence that leads a recall entry's ``members`` (`recalled_members`): the names of its saved views, and the
    rule to run one rather than compute its figure again. Empty when it carries none."""
    if not members.get("views"):
        return ""
    left = members.get("views_left", 0)
    names = ", ".join(view["name"] for view in members["views"]) + (f" and {left} more" if left else "")
    return f"Saved views over these rows: {names}; run one rather than computing its figure again."


def recalled_count(members: Mapping[str, Any]) -> int:
    """How many saved views ``members`` (`recalled_members`) stand for: those it lists and those it counts."""
    return len(members.get("views") or ()) + int(members.get("views_left") or 0)


def without_views(entry: Mapping[str, Any]) -> dict[str, Any]:
    """``entry`` with only the count of its saved views, in ``views_left``: no view and no sentence naming one.

    The count stays because an entry that dropped its views silently reads as a collection with none saved, and the
    agent then computes the figure a view already holds.
    """
    sentence, count = recalled_sentence(entry), recalled_count(entry)
    out = {key: value for key, value in entry.items() if key not in ("views", "views_left")}
    if sentence and isinstance(out.get("summary"), str):
        out["summary"] = out["summary"].removesuffix(sentence).rstrip()
    return {**out, "views_left": count} if count else out


def recalled_forms(members: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The view members of a recall entry, from ``members`` (`recalled_members`, or an entry that carries them) down
    to the smallest: as given; without the descriptions; each view by its name, the first with its call. ``[{}]``
    when there are none.

    A recall entry takes the first of these that fits in the room its rows left (`records_digest._forms`,
    `subject_records._forms`), and only their count when none fits: a view's name and one call run any of them.
    The sentence stays the same in every form, so it never names a view that a form left out.
    """
    views = members.get("views")
    if not views:
        return [{}]
    left = {"views_left": members["views_left"]} if "views_left" in members else {}
    forms = [{"views": list(views), **left},
             {"views": [{"name": view["name"], "call": view["call"]} for view in views], **left},
             {"views": [{"name": view["name"], **({"call": view["call"]} if not number else {})}
                        for number, view in enumerate(views)], **left}]
    return [form for number, form in enumerate(forms) if not number or form != forms[number - 1]]


def released_page(root, page: dict[str, Any], principal) -> dict[str, Any]:
    """``page`` as ``principal`` may read it after its release decision: its frontmatter as `released_frontmatter`
    shows it. Every surface that returns a released page passes through here, so a page read never shows more of a
    view than inspect does. Raw text that spells a dropped statement is withheld whole."""
    frontmatter = page.get("frontmatter")
    if not on_manifest(page.get("path")):
        return page
    shown = released_frontmatter(root, frontmatter, principal)
    if shown is frontmatter:
        return page
    out = {**page, "frontmatter": shown}
    out.pop("content", None)
    return out


def released_field(root, path: str, field: str, value: Any, principal) -> Any:
    """A value of the frontmatter field ``field`` of the page ``path`` that a field edit returns, old or new, as a page
    read would show it (`released_frontmatter`)."""
    from pathlib import Path

    from .. import vault

    if not _holds_sql_view({field: value}) or not on_manifest(path):
        return value
    try:
        current = vault.parse_frontmatter((Path(root) / path).read_text(encoding="utf-8"))[0] or {}
    except (OSError, UnicodeDecodeError, ValueError):
        current = {}  # without the page's identity the statement is shown only to a caller nothing is withheld from
    return released_frontmatter(root, {**current, field: value}, principal)[field]


def released_frontmatter(root, frontmatter, principal):
    """``frontmatter`` with a collection manifest's SQL views as ``principal`` may read them: each keeps its name and
    description, and loses ``sql`` and ``reads`` unless `_statement_shown` allows them, as inspect lists them. The
    same object comes back when nothing is dropped."""
    from .. import memory_refs

    if not _holds_sql_view(frontmatter):
        return frontmatter
    views = frontmatter["views"]
    host = memory_refs.read_identity(frontmatter).id
    with _shown_to(root, principal) as shown:
        withheld = {name for name, entry in views.items() if is_sql_view(entry) and not _entry_shown(shown, host, name, entry)}
    if not withheld:
        return frontmatter
    return {**frontmatter, "views": {name: released(entry) if name in withheld else entry for name, entry in views.items()}}


def released(entry: Mapping[str, Any]) -> dict[str, Any]:
    """A SQL view as a page read shows it to a caller its statement is withheld from: its description alone. A
    malformed entry may hold any other key, so nothing else is kept."""
    return {key: entry[key] for key in ("description",) if key in entry}


def released_text(root, text: str, principal) -> str:
    """``text``, a manifest that a reply hands back as a revise to send, with each SQL view as a page read shows it to
    ``principal`` (`released_frontmatter`). A revise of that text carries those views forward as they are stored."""
    from .. import automatic_collection, vault
    from ..structured_collections import CollectionError

    try:
        front = vault.parse_frontmatter(text, strict=True)[0]
    except ValueError:
        raise CollectionError("INVALID_COLLECTION_MANIFEST", "the manifest's frontmatter cannot be read") from None
    shown = released_frontmatter(root, front, principal)
    if shown is front:
        return text
    for name, entry in shown["views"].items():
        if entry is not front["views"][name]:
            text = automatic_collection.with_entry(text, "views", name, entry, "the saved view")
    return text


def kept_text(root, withheld, current, text: str) -> str:
    """The manifest text that a revise of ``current`` to ``text`` stores: each SQL view whose statement is withheld
    from the writer (``withheld``, from `withheld_views`) stays as stored. Sent as it was, or as a page read shows it,
    that view is carried forward; any other change, removal or rename of it gets the reply for a view that does not
    exist. A writer from whom nothing is withheld revises every view."""
    from .. import automatic_collection, vault

    if not current.sql_views:
        return text
    try:
        front = vault.parse_frontmatter(text, strict=True)[0]
    except ValueError:
        return text  # the revise's own parse names what is wrong
    views = front.get("views") if isinstance(front, Mapping) else None
    carried = _carried(root, {name: stored(view) for name, view in current.sql_views.items()}, views, withheld)
    for name, view in carried.items():
        text = automatic_collection.with_entry(text, "views", name, view, "the saved view")
    return text


def kept_field(root, path: str, front: Mapping[str, Any], field: str, value: Any) -> Any:
    """The value that a frontmatter field edit writes to ``field`` of the page ``path`` whose stored frontmatter is
    ``front``: for a manifest's ``views``, each SQL view whose statement is withheld from the writer is kept as
    `kept_text` keeps it, and a value that adds a SQL view or changes its sql or reads is refused (`require_saved`)."""
    from ..governance.principal import effective_principal
    from ..structured_collections import CollectionError

    if field != "views" or not on_manifest(path):
        return value
    try:
        carried = _page_carried(root, front, {**front, field: value}, effective_principal()) if _holds_sql_view(
            front) else {}
        kept = {**value, **carried} if carried else value
        require_saved(None, front.get("views"), kept)
    except CollectionError as refusal:
        raise _leaf_refusal(refusal) from None
    return kept


def require_page_kept(root, before: str | None, after: str) -> None:
    """Refuse a page write that turns the manifest page ``before`` (None for a new page) into ``after`` and changes,
    removes or renames a SQL view whose statement is withheld from the writer, with the reply for a view that does not
    exist; then one that adds a SQL view or changes its sql or reads (`require_saved`). A page write keeps its bytes as
    sent, so a view sent as a page read shows it is a change here; a revise or a field edit of ``views`` carries it
    forward."""
    from .. import vault
    from ..governance.principal import effective_principal
    from ..structured_collections import CollectionError

    def frontmatter(text: str | None) -> Mapping[str, Any]:
        try:
            found = vault.parse_frontmatter(text)[0] if text is not None else None
        except ValueError:
            found = None  # a page whose frontmatter does not parse holds no view
        return found if isinstance(found, Mapping) else {}

    front, proposed = frontmatter(before), frontmatter(after)
    try:
        if _holds_sql_view(front) and (carried := _page_carried(root, front, proposed, effective_principal())):
            raise _withheld_change(next(iter(carried)))
        require_saved(None, front.get("views"), proposed.get("views"))
    except CollectionError as refusal:
        raise _leaf_refusal(refusal) from None


def _page_carried(root, front: Mapping[str, Any], proposed: object, principal) -> dict[str, Any]:
    """`_carried` for a write of the manifest page whose stored frontmatter is ``front``. The release snapshot opens
    only when a SQL view changed, so a write that keeps every view costs no store read."""
    from .. import memory_refs

    current = front["views"]
    views = proposed.get("views") if isinstance(proposed, Mapping) else None
    if not _changed(current, views):
        return {}
    host = memory_refs.read_identity(front).id
    with _shown_to(root, principal) as shown:
        return _carried(root, current, views, lambda name: not _entry_shown(shown, host, name, current[name]))


def _changed(current: Mapping[str, Any], proposed: object) -> list[str]:
    """The SQL views of ``current``, a stored ``views`` mapping, that ``proposed`` does not hold as they are stored."""
    proposed = proposed if isinstance(proposed, Mapping) else {}
    return [name for name, entry in current.items() if is_sql_view(entry) and proposed.get(name) != entry]


def _carried(root, current: Mapping[str, Any], proposed: object, withheld) -> dict[str, Any]:
    """The SQL views of ``current`` that a write proposing the ``views`` mapping ``proposed`` must carry forward: each
    one ``withheld(name)`` holds from the writer and that ``proposed`` holds as a page read shows it, as stored. A
    removal, rename or any other change of a withheld view is refused; a view the writer can see is its to change."""
    from ..governance import egress

    proposed = proposed if isinstance(proposed, Mapping) else {}
    carried: dict[str, Any] = {}
    for name in _changed(current, proposed):
        if not withheld(name):
            continue
        sent = proposed.get(name)
        shown = released(current[name])
        # A page read also puts the marker over a reference in the description that the writer may not follow.
        if not isinstance(sent, Mapping) or (dict(sent) != shown and dict(sent) != egress.gate_artifact_references(
                root, shown, scan_all=True, by_view=True)):
            raise _withheld_change(name)
        carried[name] = current[name]
    return carried


def _withheld_change(name: str):
    """The refusal of a write that changes a view whose statement is withheld from the writer: the reply for a view
    that does not exist, naming only what a page read shows the writer, the view's name."""
    from ..structured_collections import saved_view_not_found

    refusal = saved_view_not_found()
    refusal.details.update(field=f"views.{name}", remediation=(
        f"Keep views.{name} as a page read shows it, and change this manifest with records.revise or a field edit "
        "of views, which keep that view as it is stored."))
    return refusal


def _leaf_refusal(refusal):
    """``refusal`` as a page write raises it: a ``ValueError``, as the writers' callers expect, that answers with its
    remediation and field. A `CollectionError` there answers with its code and message alone."""
    from ..cli_ops import LeafRefusal

    details = dict(refusal.details)
    remediation = details.pop("remediation", None)
    return LeafRefusal(refusal.code, refusal.reason, remediation, details=details)


@contextmanager
def _shown_to(root, principal):
    """`_statement_shown` for ``principal``, under the bound store writer's release snapshot."""
    from ..collection_store.preview import bound_writer
    from ..governance.principal import effective_principal

    writer = bound_writer(root)
    # The store's authorization answers for the principal the request runs as; any other caller sees no statement
    # unless nothing in the vault is withheld from it.
    if writer is None or principal != effective_principal():
        yield _statement_shown(root, None, principal)
        return
    with writer.read_snapshot():
        yield _statement_shown(root, writer._operation, principal)


def _entry_shown(shown, host: str | None, name: str, entry: Any) -> bool:
    from ..structured_collections import CollectionError

    try:
        view = parse(name, entry)
    except CollectionError:
        view = None  # a read set that cannot be read is shown only to a caller nothing is withheld from
    return shown(host, view)


def on_manifest(path: object) -> bool:
    """Whether the page at ``path`` is a collection manifest, the one page whose ``views`` holds saved views; another
    page's ``views`` is its own field. A read that names no path counts as one, so it withholds as a manifest read."""
    from pathlib import PurePosixPath

    from ..structured_collections import MANIFEST_FILENAME

    # Case folds: a case-insensitive vault serves the manifest under any spelling of its name, so an exact match
    # would let `_Collection.md` skip the withholding.
    return path is None or PurePosixPath(str(path)).name.casefold() == MANIFEST_FILENAME.casefold()


def _holds_sql_view(frontmatter) -> bool:
    views = frontmatter.get("views") if isinstance(frontmatter, Mapping) else None
    return isinstance(views, Mapping) and any(is_sql_view(entry) for entry in views.values())


def _statement_shown(root, operation, principal):
    """Whether a caller sees a SQL view's ``sql`` and ``reads``, as ``shown(host collection id, view)``: only when nothing
    the view reads is withheld from it, since a statement can name what a withheld collection holds. That is a caller
    from whom nothing in the vault is withheld, or one that reads the host and every collection in ``reads`` whole."""
    from ..governance import egress

    unrestricted = egress.unrestricted_content_access(root, principal)
    whole: dict[str, bool] = {}

    def shown(host: str | None, view: Mapping[str, Any] | None) -> bool:
        if unrestricted:
            return True
        if operation is None or host is None or view is None:
            return False
        for cid in (host, *collections_read(view)):
            if cid not in whole:
                whole[cid] = _reads_whole(operation, cid)
            if not whole[cid]:
                return False
        return True

    return shown


def _reads_whole(operation, cid: str) -> bool:
    """Whether the caller reads the collection ``cid`` with every field it declares, as governed SQL decides it."""
    from ..structured_collections import CollectionError
    from .errors import QueryError

    try:
        if operation.decision(operation.manifest_subject(cid)).level < 6:
            return False
        return operation.holds_every_field(operation.field_manifest(cid))
    except (CollectionError, QueryError, ValueError):
        return False

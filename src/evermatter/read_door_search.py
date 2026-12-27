"""What a search asks of the read door beyond what every read does (design D10 of ``move-the-evermatter-core-to-rust``).

A search names many pages in one reply: its hits, and beside them the page that led to a hit, a linked picture, a page
that cites one or that replaced it. The engine sends a record of each, and ``withheld`` decides the release of all of
them. A hit without a record would leave undecided, so ``hits`` passes such a reply.

``known_refusal`` names the searches that the engine never answers. They go to the worker before anything waits for them.
The engine does not know ``deep``: it finds the same hits without it, and ``packed`` adds their pack as the worker does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import read_engine_client
from .read_door_serve import Pass

COMMAND = "ask_memory"


def known_refusal(arguments: dict[str, Any]) -> str | None:
    """Why the engine refuses this search whatever the vault holds, or None. ``native/test_read_door_search.py`` holds
    each answer about the arguments against the engine's own. Of a setting the engine is not told: this door alone passes."""
    from . import read_engine_search_state, read_engine_settings

    if read_engine_settings.leaves_search():
        return "surface"
    if arguments.get("continuation") is not None:
        # Only the worker holds the governed projection snapshots these tokens name.
        return "search_more_unported"
    unit_search = bool(arguments.get("categories") or arguments.get("kinds"))
    if arguments.get("deep") and arguments.get("graph_enrich"):
        return "graph_enrich_unported"
    if unit_search and arguments.get("deep"):
        # The worker packs unit hits, while the door's pack takes page hits.
        return "unit_search_unported"
    if not unit_search and arguments.get("projects") and (arguments.get("query") or "").strip():
        # Python also says how many matches belong to no project (`commands._unfiled_matches_notice`).
        return "projects_unported"
    if not unit_search and read_engine_search_state.reranks(arguments.get("query") or "", arguments.get("rerank")):
        return "reranker"
    return None


def frame_state(root: Path) -> tuple[dict[str, Any], list[str]]:
    """The frame's ``state.search``, and the names of the files beside the store that the engine then reads."""
    from . import read_engine_search_state
    from .collection_store import connection

    try:
        search = read_engine_search_state.search_frame_state(root)
    except read_engine_search_state.OverlayMoved:
        raise Pass("vocabulary_moved") from None
    except connection.CollectionStoreError:
        raise Pass("store_closed") from None
    vectors, images = search["vectors"], search["images"]
    return search, [search["values"]["file"], *([vectors["sidecar"]["file"]] if vectors else []),
                    *([images["file"]] if images else [])]


# The WAL can change without a change to the database file.
FaceStamp = tuple[tuple[int, ...] | None, ...]


def face_stamp(root: Path) -> FaceStamp:
    """The files that can change a person restriction while the door is preparing its reply."""
    from . import face_store

    def stamp(path: Path) -> tuple[int, ...] | None:
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        except OSError:
            raise Pass("people_store") from None
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    stores = (face_store.index_path(root), face_store.people_path(root))
    return tuple(stamp(path) for db in stores for path in (db, db.with_name(db.name + "-wal")))


def face_frame(root: Path, people: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Reuse the worker's owner and deployment checks and its Unicode name keys."""
    import sqlite3

    from . import cli_ops, face_search, lexstore, picture_words, reserved_paths
    from .governance import projection_runtime

    try:
        if projection_runtime.load_active_projection_runtime(root) is not None:
            raise face_search.owner_only()
        restriction = face_search.admit(root, people)
    except (cli_ops.OpError, OSError, sqlite3.Error, projection_runtime.ProjectionRuntimeUnavailable):
        raise Pass("people_store") from None
    if not lexstore.maintained_content_index_enabled():
        raise Pass("people_unported")
    return {
        "names": restriction.names,
        "generation": restriction.generation,
        "picture_words": picture_words.enabled(),
    }, [reserved_paths.FACE_INDEX_PATH, reserved_paths.FACE_PEOPLE_PATH]


def hits(answer: read_engine_client.EngineReply) -> list[str]:
    """The page or dataset of each hit, as the search's log row names them. Passes a reply that shows a hit that no
    record names: nothing here could decide its release. A search that finds nothing has none, and leaves."""
    logged = [row["path"] for intent in answer.intents if intent["kind"] == "query_log" for row in intent["top_k"]]
    hits = answer.reply["hits"]
    if len(logged) != len(hits):
        raise Pass("unrecorded")
    # The worker's query log only looks for page fields. A unit names its parent in the hit instead.
    shown = [hit.get("parent_path") if hit.get("result_type") == "semantic_unit" else path
             for hit, path in zip(hits, logged, strict=True)]
    if not {record["path"] for record in answer.records}.issuperset(shown):
        raise Pass("unrecorded")
    return shown


def commits(root: Path) -> tuple[int, int] | None:
    """The last commit of a page and of a collection, which the store counts apart. None when the vault is in files."""
    from .collection_store import connection, schema
    from .vault_store import mode, read

    try:
        if not mode.store_mode_for_reads(root):
            return None
        with read.snapshot(root) as view:
            [collections] = view.connection.execute(
                "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key = ?", (schema.META_COMMIT_SEQ,)).fetchone()
            return view.revision, collections
    except connection.CollectionStoreError:
        raise Pass("store_closed") from None


def packed(root: Path, answer: read_engine_client.EngineReply, shown: list[str], arguments: dict[str, Any],
           before: tuple[int, int] | None) -> dict[str, Any]:
    """The reply, with the pack of its released hits when the search is ``deep``. The pack reads the pages again, so it
    is made only when nothing was saved since ``before``, the ``commits`` that were the last ones when the engine was
    asked, and it leaves only when nothing was saved until it was made."""
    if not arguments.get("deep"):
        return answer.reply
    from . import commands

    if commits(root) != before:
        raise Pass("store_moved")
    reply = commands.deep_engine_reply(root, answer.reply, shown, purpose=arguments.get("purpose"))
    if commits(root) != before:
        raise Pass("store_moved")
    return reply


def withheld(root: Path, answer: read_engine_client.EngineReply, _arguments: dict[str, Any]) -> list[str]:
    """The pages that the reply names and that may not leave now. A dataset's values are raw content, so they leave at
    the full level or not at all, as ``egress.annotate_hits`` decides it."""
    from .governance import egress

    paths = dict.fromkeys(record["path"] for record in answer.records)
    raw = {record["path"] for record in answer.records if record.get("whole")}
    released = egress.release_among(root, raw, level=egress.LEVEL_FULL) | egress.release_among(
        root, (path for path in paths if path not in raw), level=egress.RELEASE_FLOOR)
    return [path for path in paths if path not in released]

"""What becomes of a save that its check found wrong, until somebody has put it right (OpenSpec change
`move-the-evermatter-core-to-rust`, D12).

`save_check` finds the save and withdraws its command. The person must hear of it, so the next reply of the assistant says
which page or row it is and what the assistant does now, in the notice that tells of failed saves (`said`). The journal of
the save supplies what the person had asked for, and the history of the page its earlier text. Nothing here rewrites a page
by itself: it may have changed since the save, and only somebody who reads it can tell what to keep.

A finding leaves the status and the notice when the page or the row was put right, when the owner has turned its command on
again (`still_open`), or when the owner says that nothing is to be done (`evermatter save-core seen`).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

from . import private_state, save_audit, state_paths
from .save_audit import NO_JOURNAL

log = logging.getLogger(__name__)

#: Every line about a wrong save starts so, which tells it from the lines about failed saves.
PREFIX = "Wrong save: "
#: The findings that the owner has seen lie beside the record of the checks. Only the command line writes them.
SEEN_STEM, KEPT_SEEN = "checks-seen", 200
#: How long after a reply has told what to do the next one tells it again, if the finding is still open.
TOLD_AGAIN_SECONDS = 600.0
#: How many wrong saves one reply tells of, and how much of a request it quotes.
SAID_SAVES, SAID_REQUEST_CHARS = 3, 2_000
_UPDATED = re.compile(r"^updated:.*\n", re.MULTILINE)
_told: dict[str, float] = {}
_LOCK = threading.Lock()


# --- the journal of a save --------------------------------------------------------------------


def _journal(vault: Path, token: str) -> tuple[dict[str, Any], dict[str, str]]:
    """What the caller of the save asked for, and the text of each page that the save replaced. Both empty where the journal
    cannot be read. The core itself wrote it, before the save."""
    from . import save_audit_saves

    try:
        return save_audit_saves.request_of(SimpleNamespace(journals=save_audit.journals_of(vault)), token)
    except (OSError, *save_audit_saves._DAMAGED):
        return {}, {}


def request(vault: Path, token: str) -> dict[str, Any]:
    """The request and the earlier texts of one save, for the owner on the machine of the service."""
    args, earlier = _journal(vault, token)
    return {"token": token, "request": args or None, "earlier_text": earlier}


# --- what is still open -----------------------------------------------------------------------


def seen(vault: Path) -> dict[str, str]:
    """The saves whose finding the owner has closed, each with the time."""
    try:
        return dict(json.loads((state_paths.vault_state_dir(vault) / save_audit.STORE_DIRNAME / f"{SEEN_STEM}.json").read_text("utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


def place_in_store(vault: Path) -> dict[str, int]:
    """The newest entries of the pages' trail and of the rows' history. What repairs a save comes after them."""
    from .collection_store import connection

    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as conn:
        page, row = conn.execute("SELECT (SELECT coalesce(max(seq), 0) FROM store_audit), (SELECT coalesce(max(txn_id), 0) FROM txns)").fetchone()
    return {"after_page_change": page, "after_row_change": row}


def close(vault: Path, tokens: Iterable[str]) -> None:
    """Keep that the owner has seen the findings on these saves."""
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    kept = {**seen(vault), **dict.fromkeys(tokens, now)}
    store = private_state.store(vault, save_audit.STORE_DIRNAME)
    private_state.write_record(store, SEEN_STEM, dict([*kept.items()][-KEPT_SEEN:]), temp_suffix=".tmp", durable=True)


def not_seen(vault: Path, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    closed = seen(vault) if found else {}
    return [each for each in found if each["token"] not in closed]


def still_open(vault: Path, record: dict[str, Any]) -> None:
    """Take out of the ``record`` of the checks what is put right, seen by the owner, or of a command that is on again."""
    from . import save_route
    from .collection_store import connection

    turned_on = {command for command in record["withdrawn"] if command not in record["owed"] and save_route.is_on(command)}
    record["withdrawn"] = {command: at for command, at in record["withdrawn"].items() if command not in turned_on}
    if turned_on and not record["withdrawn"]:
        turned_on.add(NO_JOURNAL)  # such a save had withdrawn every command
    found = [each for each in not_seen(vault, record["found"]) if each["command"] not in turned_on]
    if found:
        with closing(connection.open_reader(connection.store_path(vault), governed=False)) as conn:
            found = [each for each in found if not _is_repaired(vault, conn, each)]
    record["found"] = found


def _is_repaired(vault: Path, conn: sqlite3.Connection, finding: dict[str, Any]) -> bool:
    from . import structured_collections
    from .save_audit_scopes import is_of_scopes
    from .vault_store.write import ENDS_A_LIFE

    place, after = finding["page"], finding["after_page_change"]
    if place is None:
        return False
    if (row := structured_collections.parse_row_ref(place)) is not None:
        return conn.execute(
            "SELECT 1 FROM txns AS t JOIN audit_effects AS e USING (txn_id) WHERE t.collection_id = ? AND e.item_key = ? "
            "AND t.txn_id > ? LIMIT 1", (*row[1:], finding["after_row_change"])).fetchone() is not None
    changes, is_gone = conn.execute(
        f"SELECT count(*), max({ENDS_A_LIFE}) FROM store_audit WHERE path = ? AND seq > ?",  # noqa: S608
        (place, after)).fetchone()
    earlier = _journal(vault, finding["token"])[1].get(place)
    if not changes or is_gone or earlier is None or all(map(is_of_scopes, finding["classes"])):
        return bool(changes)  # a new page was corrected, the page is gone, or its rows were made again
    return _bare(earlier) in {_bare(text) for text in _texts_since(conn, place, earlier, after)}


def _bare(text: str) -> str:
    """A page's text without the date that every change stamps."""
    return _UPDATED.sub("", text, count=1).strip()


def _texts_since(conn: sqlite3.Connection, path: str, earlier: str, after: int) -> Iterable[str]:
    """The text of a page now, and as it was before each of its changes ``after`` that entry of the trail: somebody who puts the earlier text back
    may have saved the request again since."""
    from . import compiled_history, memory_refs
    from .vault import parse_frontmatter

    for (body,) in conn.execute("SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", (path,)):
        yield body
    identity = memory_refs.read_identity(parse_frontmatter(earlier)[0]).id
    if identity is None:
        return  # such a page has no history
    folder = compiled_history.history_dir(memory_refs.memory_ref(identity))
    for (body,) in conn.execute(
        "SELECT CAST(p.body AS TEXT) FROM store_pages AS p WHERE p.path >= ? AND p.path < ? AND EXISTS (SELECT 1 FROM store_audit "
        "AS a WHERE a.path = p.path AND a.seq > ?)", (f"{folder}/", f"{folder}0", after)):
        try:
            yield str(json.loads(body)["prior"]["source"])
        except (ValueError, KeyError, TypeError):
            continue


# --- what the person hears --------------------------------------------------------------------


class Said(NamedTuple):
    """The lines about wrong saves in one reply, and what is left of them for a caller who may not see stored details."""

    lines: tuple[str, ...] = ()
    without_names: tuple[str, ...] = ()


def said(vault_root: Path, who: Any, *, brief: bool = False) -> Said:
    """What the reply to the caller ``who`` tells of wrong saves.

    One reply tells what to do, and the next one only ten minutes later, so that two conversations do not repair one page.
    ``brief`` is for a reply without room: it names the page, and leaves the telling to the reply that reads it.
    """
    from . import write_intake

    if not save_audit.enabled():
        return Said()  # no save goes to the core here
    try:
        findings = _untold(Path(vault_root))
        if not findings or write_intake.unverified_acceptance() or not write_intake._unsettled_scopes(who):  # noqa: SLF001
            return Said()
        general = (f"{PREFIX}Evermatter stored {len(findings)} of its saves other than asked and has stopped the part that did. "
                   "Tell the person; `evermatter status` on the machine of the service names each.",)
        if not write_intake._stored_details_admitted(vault_root, who):  # noqa: SLF001
            return Said(general, general)
        chosen = [*findings.items()][:SAID_SAVES]
        if brief:
            return Said(tuple(f"{PREFIX}Evermatter stored {_places(each)} other than asked. Read it with read_page or in its collection: "
                              "the notice of that reply says what was asked and how to put it right." for _token, each in chosen), general)
        with _LOCK:
            _told.update(dict.fromkeys((token for token, _each in chosen), time.monotonic()))
        return Said(tuple(_instruction(Path(vault_root), token, each) for token, each in chosen), general)
    except Exception:  # noqa: BLE001 - a notice must never cost the reply that carries it
        log.warning("the notice of a wrong save could not be made", exc_info=True)
        return Said()


def _untold(vault: Path) -> dict[str, list[dict[str, Any]]]:
    """The open findings by save, without those that a reply has told of just now."""
    from . import save_check

    record = save_check._read(vault)
    findings: dict[str, list[dict[str, Any]]] = {}
    for each in not_seen(vault, record["found"] if record else []):
        findings.setdefault(each["token"], []).append(each)
    since = time.monotonic() - TOLD_AGAIN_SECONDS
    with _LOCK:
        return {token: each for token, each in findings.items() if _told.get(token, since) <= since}


def _places(findings: list[dict[str, Any]]) -> str:
    from . import structured_collections

    places = {each["page"]: None for each in findings if each["page"]}
    return ", ".join(f"the row {place}" if structured_collections.parse_row_ref(place) else f'the page "{place}"' for place in places) or "a page"


def _instruction(vault: Path, token: str, findings: list[dict[str, Any]]) -> str:
    """What went wrong with one save and what the assistant does now, on one line."""
    from .save_audit_saves import made_ms
    from .save_audit_scopes import is_of_scopes
    from .structured_collections import parse_row_ref

    asked, earlier = _journal(vault, token)
    moment = dt.datetime.fromtimestamp(made_ms(token) / 1000, dt.UTC).strftime("%Y-%m-%d %H:%M UTC")
    command = findings[0]["command"]
    start = f"{PREFIX}Evermatter stored {_places(findings)} other than asked ({'' if command == NO_JOURNAL else f'{command}, '}{moment})."
    if all(is_of_scopes(cls) for each in findings for cls in each["classes"]):
        return (f"{start} The text is right. Wrong was the entry that says who may read it. Tell the person. Nothing is to be saved again: "
                f"Evermatter makes that entry again by itself. The owner closes this with `evermatter save-core seen {token}`.")
    text = json.dumps(asked, ensure_ascii=False)
    request_said = ("Its request cannot be read any more, so ask the person what it was." if not asked
                    else f"What was asked: {text}" if len(text) <= SAID_REQUEST_CHARS
                    else f"The request is long: `evermatter save-core request {token}` prints it on the machine of the service.")
    pages = {each["page"] for each in findings}
    if any(place and parse_row_ref(place) for place in pages):
        steps = "Read the row as it is now and edit it so that it has the values that were asked for."
    elif pages & earlier.keys():
        steps = ("Read the page as it is now, and with read_page, part history. Put the text from before that save back with edit_note, action "
                 "revert, save again what was asked, and keep what others have changed since.")
    else:
        steps = "Read the page as it is now, compare it with what was asked, and correct it."
    beside = sorted({page for each in findings for page in each.get("beside", ())})
    return " ".join(filter(None, (
        start, "Tell the person in plain words, then put it right now.", steps,
        beside and f"The same save wrote {', '.join(beside)}, so look there too.", request_said)))


def split(notice: str | None) -> tuple[str | None, bool]:
    """A reply's notice without the lines about wrong saves, and whether it had any."""
    every = (notice or "").split("\n")
    rest = [line for line in every if not line.startswith(PREFIX)]
    return ("\n".join(rest) or None, True) if len(rest) < len(every) else (notice, False)

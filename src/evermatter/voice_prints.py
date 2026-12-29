"""Voice prints: the voiceprints of voices that no profile names, and the voices they form (design D7, D8).

A print is stored biometric data about a person who did not consent to it, so:

- Prints stay off until the owner turns them on at a terminal (`evermatter voice-prints on`). A Cloud or
  hosted deployment stores none. While the speaker policy lacks `print_join` or `print_margin`, nothing is
  stored even with prints on: a print that can never join a voice can never be named or raise an item.
- The store is one SQLite database in an owner-only directory of the state directory, with `secure_delete`
  on, so a removed row's bytes are overwritten in the file. Its registry family is rebuildable, so no backup
  carries it, and a restored account keeps prints off until the owner turns them on again.
- A sweep at each print write and at each worker start deletes the prints of every recording whose Source
  no longer resolves, and each voice heard in one recording only for longer than `single_recording_days`.

Reading the setting never creates the store: an account that never turned prints on has no store at all.
"""

from __future__ import annotations

import json
import logging
import secrets
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from . import private_state, reserved_paths, state_paths

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
BUSY_TIMEOUT_MS = 5000
#: A voice's states (design D8). An ignored voice raises no item and keeps at most `ignored_prints_max` prints.
OPEN, IGNORED = "open", "ignored"
#: The most sample spans a print keeps for the owner to hear who it is.
SAMPLES_PER_PRINT = 3
#: How long prints wait for their recording's result to be published.
WAITING_DAYS = 1
TURN_ON_COMMAND = "evermatter voice-prints on"
CONFIRMATION = "turn voice prints on"
#: What the owner reads before turning prints on.
DISCLOSURE = (
    "Turning voice prints on keeps a voiceprint of each voice in your recordings that no voice profile "
    "names: a vector computed from that person's speech, which can recognise the same voice in later "
    "recordings. With it the store keeps the recording's reference, the times the voice spoke and up to "
    "three sample times. It stays in this account's state directory, outside the vault: never in a page, "
    "an export, a search result or a backup. A voice heard in one recording only is deleted after the "
    "speaker policy's `single_recording_days`, and the prints of a recording that you remove go at the next print or start of the service. "
    "When a voice recurs, the review queue asks you to name it, ignore it or forget it. "
    "The people you record have not agreed to this, and their consent is not yours to give: turn prints "
    "on only where you may keep a voiceprint of everyone you record. `evermatter voice-prints off` stops "
    "new prints and deletes every stored print."
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS consent (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    consent_at TEXT NOT NULL,
    surface TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS voices (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prints (
    id INTEGER PRIMARY KEY,
    voice_id TEXT NOT NULL REFERENCES voices (id) ON DELETE CASCADE,
    source_ref TEXT NOT NULL,
    centroid BLOB NOT NULL,
    seconds REAL NOT NULL,
    turns TEXT NOT NULL,
    samples TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS waiting (
    token TEXT PRIMARY KEY,
    found TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS prints_by_source ON prints (source_ref);
CREATE INDEX IF NOT EXISTS prints_by_voice ON prints (voice_id, created_at);
"""


def store_dir(vault_root: Path) -> Path:
    return state_paths.vault_state_dir(vault_root) / reserved_paths.VOICE_PRINTS_DIRNAME


def store_path(vault_root: Path) -> Path:
    return state_paths.vault_state_dir(vault_root) / reserved_paths.VOICE_PRINTS_PATH


def _connect(vault_root: Path, *, create: bool) -> sqlite3.Connection | None:
    """The store, created with its owner-only directory when `create`; None when it does not exist and may not be created."""
    path = store_path(vault_root)
    if not create and not path.is_file():
        return None
    if create:
        private_state.store(vault_root, reserved_paths.VOICE_PRINTS_DIRNAME)
    connection = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000)
    try:
        # Overwrite a removed row's bytes in the file: a forgotten voice must not stay readable on disk.
        connection.execute("PRAGMA secure_delete=ON")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise sqlite3.DatabaseError(f"the voice-print store has schema version {version}; this release reads {SCHEMA_VERSION}")
        if version < SCHEMA_VERSION:
            with connection:
                connection.executescript(_SCHEMA)
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    except BaseException:
        connection.close()
        raise
    return connection


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def deployment_refusal() -> str | None:
    """Why this deployment stores no print, or None when it may: a Cloud or hosted cell never does."""
    from . import cloud_cell

    if cloud_cell.cloud_mode_enabled() or cloud_cell.hosted_mode_enabled():
        return "a Cloud or hosted deployment stores no voice print"
    return None


def consent_at(vault_root: Path) -> str | None:
    """When the owner turned prints on, or None while they are off. Never creates the store."""
    connection = _connect(vault_root, create=False)
    if connection is None:
        return None
    with closing(connection):
        row = connection.execute("SELECT consent_at FROM consent WHERE id = 1").fetchone()
    return row[0] if row else None


def wanted(vault_root: Path, policy=None) -> bool:
    """Whether a recording processed now stores its prints: prints on, the join values present, a personal deployment."""
    from . import speaker_policy

    policy = policy or speaker_policy.current()
    return policy.join_on and deployment_refusal() is None and consent_at(vault_root) is not None


def turn_on(vault_root: Path, *, surface: str = "cli", now: datetime | None = None) -> bool:
    """Record the owner's consent, given at a terminal after the disclosure. Returns whether prints are stored now.

    The CLI command is the only caller: no flag and no agent-reachable operation records consent.
    """
    from . import speaker_policy

    refusal = deployment_refusal()
    if refusal is not None:
        raise PermissionError(refusal)
    with closing(_connect(vault_root, create=True)) as connection, connection:
        connection.execute(
            "INSERT OR IGNORE INTO consent (id, consent_at, surface) VALUES (1, ?, ?)",
            (_now(now).isoformat(timespec="seconds"), surface),
        )
    return speaker_policy.current().join_on


def turn_off(vault_root: Path) -> dict[str, object]:
    """Stop new prints and delete every print and voice, then the store's files. Returns the counts and what remains."""
    counts: dict[str, int | None] = {"prints": 0, "voices": 0}
    try:
        connection = _connect(vault_root, create=False)
        if connection is not None:
            with closing(connection):
                counts["prints"] = connection.execute("SELECT COUNT(*) FROM prints").fetchone()[0]
                counts["voices"] = connection.execute("SELECT COUNT(*) FROM voices").fetchone()[0]
                with connection:
                    # Rows first, with secure_delete on, so their bytes are overwritten before the files go.
                    for table in ("waiting", "prints", "voices", "consent"):
                        connection.execute(f"DELETE FROM {table}")
    except sqlite3.DatabaseError as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise  # another process writes: the owner runs `off` again
        # A store that is damaged, cannot be opened or is of a newer release: its files still go, but nothing in it
        # can be counted.
        counts = {"prints": None, "voices": None}
    remaining = []
    directory = store_dir(vault_root)
    try:
        entries = sorted(directory.iterdir())
    except FileNotFoundError:
        entries = []
    for entry in entries:
        try:
            entry.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            remaining.append(f"{reserved_paths.VOICE_PRINTS_DIRNAME}/{entry.name}")
    try:
        directory.rmdir()
    except FileNotFoundError:
        pass
    except OSError:
        remaining.append(reserved_paths.VOICE_PRINTS_DIRNAME)
    return {**counts, "remaining": remaining}


@dataclass(frozen=True)
class Candidate:
    """One unnamed voice of a recording, as diarization measured it: what a print is stored from."""

    centroid: np.ndarray
    seconds: float
    turns: tuple[tuple[float, float], ...]
    samples: tuple[tuple[float, float], ...]

    def payload(self) -> dict:
        return {
            "centroid": [float(x) for x in np.asarray(self.centroid, dtype=np.float32).ravel()],
            "seconds": self.seconds,
            "turns": [list(span) for span in self.turns],
            "samples": [list(span) for span in self.samples],
        }

    @classmethod
    def from_payload(cls, value: Mapping) -> Candidate:
        return cls(
            centroid=np.asarray(value["centroid"], dtype=np.float32),
            seconds=float(value["seconds"]),
            turns=tuple((float(s), float(e)) for s, e in value["turns"]),
            samples=tuple((float(s), float(e)) for s, e in value["samples"]),
        )


#: Bounds on a print that crosses the job store from the media child: a diarized recording's voices, a speaker
#: embedding's width and a voice's turns. A payload beyond them is malformed, not a long recording's.
_MAX_PRINTS, _MAX_WIDTH, _MAX_TURNS = 64, 4096, 20000


def checked_payload(value: object) -> list[dict] | None:
    """`value` as stored print payloads, or None when it is not a list of well-formed, bounded prints."""
    if not isinstance(value, list) or len(value) > _MAX_PRINTS:
        return None
    checked = []
    for item in value:
        try:
            candidate = Candidate.from_payload(item)
        except (KeyError, TypeError, ValueError):
            return None
        width = candidate.centroid.size
        spans = (*candidate.turns, *candidate.samples)
        if (
            candidate.centroid.ndim != 1 or not 0 < width <= _MAX_WIDTH or len(candidate.turns) > _MAX_TURNS
            or len(candidate.samples) > SAMPLES_PER_PRINT
            or not np.all(np.isfinite(candidate.centroid)) or not np.isfinite(candidate.seconds)
            or any(not (np.isfinite(start) and np.isfinite(end) and start <= end) for start, end in spans)
        ):
            return None
        checked.append(candidate.payload())
    return checked


def candidates(
    turns: Sequence[tuple[float, float, str]],
    vectors: Sequence[np.ndarray | None],
    *,
    speaker_of: Mapping[str, str],
    claimed: Iterable[str],
    named_turns: Iterable[int],
    policy,
) -> list[Candidate]:
    """The prints a recording would store: one per speaker that no profile claims (D7).

    `speaker_of` maps each diarization label to its speaker (clusters the matcher grouped share one), and
    `claimed` holds the speakers a profile named. A speaker whose named turns hold at least `named_share` of
    its speech is mostly a known voice, and gives no print; otherwise its print is computed from its unnamed
    turns, which must hold at least `min_print_seconds` of speech.
    """
    claimed = set(claimed)
    named = set(named_turns)
    by_speaker: dict[str, list[int]] = {}
    for index, (_start, _end, raw) in enumerate(turns):
        by_speaker.setdefault(speaker_of.get(raw, raw), []).append(index)
    found = []
    for speaker, indexes in by_speaker.items():
        if speaker in claimed:
            continue
        total = sum(turns[i][1] - turns[i][0] for i in indexes)
        named_seconds = sum(turns[i][1] - turns[i][0] for i in indexes if i in named)
        if total <= 0 or named_seconds >= policy.named_share * total:
            continue
        unnamed = [i for i in indexes if i not in named]
        seconds = sum(turns[i][1] - turns[i][0] for i in unnamed)
        embedded = [vectors[i] for i in unnamed if vectors[i] is not None]
        if seconds < policy.min_print_seconds or not embedded:
            continue
        spans = tuple((turns[i][0], turns[i][1]) for i in unnamed)
        longest = sorted(spans, key=lambda span: span[0] - span[1])[:SAMPLES_PER_PRINT]
        found.append(Candidate(
            centroid=np.mean(np.stack(embedded), axis=0).astype(np.float32),
            seconds=seconds, turns=spans, samples=tuple(sorted(longest)),
        ))
    return found


@dataclass(frozen=True)
class Print:
    source_ref: str
    centroid: np.ndarray
    seconds: float
    turns: tuple[tuple[float, float], ...]
    samples: tuple[tuple[float, float], ...]
    created_at: str


@dataclass(frozen=True)
class Voice:
    id: str
    state: str
    prints: tuple[Print, ...]

    @property
    def recordings(self) -> list[str]:
        """The Source refs of the recordings that hold the voice, each once, oldest print first."""
        return list(dict.fromkeys(p.source_ref for p in sorted(self.prints, key=lambda p: p.created_at)))

    @property
    def centroid(self) -> np.ndarray:
        return np.mean(np.stack([p.centroid for p in self.prints]), axis=0).astype(np.float32)


def _print_of(row) -> Print:
    source_ref, blob, seconds, turns, samples, created_at = row
    return Print(
        source_ref=source_ref, centroid=np.frombuffer(blob, dtype=np.float32).copy(), seconds=float(seconds),
        turns=tuple(tuple(span) for span in json.loads(turns)), samples=tuple(tuple(span) for span in json.loads(samples)),
        created_at=created_at,
    )


def _voices(connection: sqlite3.Connection, voice_id: str | None = None) -> list[Voice]:
    where, args = ("WHERE v.id = ?", (voice_id,)) if voice_id is not None else ("", ())
    rows = connection.execute(
        "SELECT v.id, v.state, p.source_ref, p.centroid, p.seconds, p.turns, p.samples, p.created_at "
        f"FROM voices v JOIN prints p ON p.voice_id = v.id {where} ORDER BY v.id, p.created_at, p.id",
        args,
    ).fetchall()
    grouped: dict[str, tuple[str, list[Print]]] = {}
    for row in rows:
        grouped.setdefault(row[0], (row[1], []))[1].append(_print_of(row[2:]))
    return [Voice(voice, state, tuple(prints)) for voice, (state, prints) in grouped.items()]


def voices(vault_root: Path) -> list[Voice]:
    """Every voice with its prints; empty when the store does not exist."""
    connection = _connect(vault_root, create=False)
    if connection is None:
        return []
    with closing(connection):
        return _voices(connection)


def voice(vault_root: Path, voice_id: str) -> Voice | None:
    connection = _connect(vault_root, create=False)
    if connection is None:
        return None
    with closing(connection):
        found = _voices(connection, voice_id)
    return found[0] if found else None


def _covered(old: Sequence[Sequence[float]], new: Sequence[Sequence[float]]) -> float:
    """The seconds of `old` that `new` covers; both are a speaker's disjoint turns, swept once in start order."""
    old, new = sorted(old), sorted(new)
    covered, i, j = 0.0, 0, 0
    while i < len(old) and j < len(new):
        covered += max(0.0, min(old[i][1], new[j][1]) - max(old[i][0], new[j][0]))
        if old[i][1] <= new[j][1]:
            i += 1
        else:
            j += 1
    return covered


def record(
    vault_root: Path,
    source_ref: str,
    found: Sequence[Candidate],
    *,
    policy=None,
    now: datetime | None = None,
    gone: Callable[[str], bool] | None = None,
) -> list[str]:
    """Replace the prints of the recording `source_ref` with `found`; the voice id of each, in order.

    A new print keeps the voice of the recording's old print whose speech it covers by more than half,
    as `speaker_names.carry` keeps a name. Otherwise it joins the nearest voice that clears `print_join` and
    beats the runner-up by `print_margin`, or starts a voice. No voice takes two prints of one recording.
    Stores nothing unless prints are wanted (`wanted`), and runs the sweep after the write.
    """
    from . import speaker_policy
    from .speaker_attribution import join_target

    policy = policy or speaker_policy.current()
    if not wanted(vault_root, policy):
        return []
    at = _now(now).isoformat(timespec="seconds")
    ids: list[str] = []
    # The consent row is in the store, so a store that `turn_off` deleted meanwhile is not made again.
    store = _connect(vault_root, create=False)
    if store is None:
        return []
    with closing(store) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")  # consent is read under the write that depends on it
        if connection.execute("SELECT 1 FROM consent WHERE id = 1").fetchone() is None:
            return []
        old = connection.execute(
            "SELECT voice_id, turns, created_at FROM prints WHERE source_ref = ?", (source_ref,)
        ).fetchall()
        connection.execute("DELETE FROM prints WHERE source_ref = ?", (source_ref,))
        # The voices of other recordings; a voice heard only here is carried below or emptied.
        known = {v.id: v for v in _voices(connection)}
        taken: set[str] = set()
        for candidate in found:
            # A carried print keeps its first time, so diarizing again does not restart a voice's expiry.
            target, created = next(
                ((voice_id, created) for voice_id, turns, created in old
                 if voice_id not in taken
                 and 2 * _covered(json.loads(turns), candidate.turns) > _seconds(json.loads(turns))),
                (None, at),
            )
            if target is None:
                others = [v for v in known.values() if v.id not in taken]
                index = join_target(
                    [v.centroid for v in others], candidate.centroid, join=policy.print_join, margin=policy.print_margin,
                )
                target = others[index].id if index is not None else None
            if target is None:
                target = f"voice-{secrets.token_hex(4)}"
                connection.execute("INSERT INTO voices (id, state, created_at) VALUES (?, ?, ?)", (target, OPEN, at))
            taken.add(target)
            connection.execute(
                "INSERT INTO prints (voice_id, source_ref, centroid, seconds, turns, samples, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (target, source_ref, np.asarray(candidate.centroid, dtype=np.float32).tobytes(), candidate.seconds,
                 json.dumps([list(s) for s in candidate.turns]), json.dumps([list(s) for s in candidate.samples]), created),
            )
            ids.append(target)
        _cap_ignored(connection, policy.ignored_prints_max)
    sweep(vault_root, policy=policy, now=now, gone=gone)
    return ids


def hand_over(vault_root: Path, found: Sequence[Mapping], *, now: datetime | None = None) -> str | None:
    """Keep the prints a media child measured until its result is published; the token that `take` asks for.

    They wait in this store and never in the media job ledger, which backups copy and which does not
    overwrite what it deletes. None while prints are off.
    """
    connection = _connect(vault_root, create=False)
    if connection is None:
        return None
    token = secrets.token_hex(16)
    with closing(connection), connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM consent WHERE id = 1").fetchone() is None:
            return None
        connection.execute(
            "INSERT INTO waiting (token, found, created_at) VALUES (?, ?, ?)",
            (token, json.dumps(list(found)), _now(now).isoformat(timespec="seconds")),
        )
    return token


def take(vault_root: Path, token: str) -> list[dict] | None:
    """The prints that wait under `token`, removed from the wait; None when none wait or they are malformed."""
    connection = _connect(vault_root, create=False)
    if connection is None:
        return None
    with closing(connection), connection:
        row = connection.execute("DELETE FROM waiting WHERE token = ? RETURNING found", (token,)).fetchone()
    try:
        return None if row is None else checked_payload(json.loads(row[0]))
    except ValueError:
        return None


def _seconds(spans: Iterable[Sequence[float]]) -> float:
    return sum(end - start for start, end in spans)


def _cap_ignored(connection: sqlite3.Connection, keep: int) -> None:
    """Drop the oldest prints of each ignored voice beyond `keep`; its centroid is the mean of the prints it keeps."""
    connection.execute(
        "DELETE FROM prints WHERE id IN (SELECT id FROM (SELECT p.id, ROW_NUMBER() OVER "
        "(PARTITION BY p.voice_id ORDER BY p.created_at DESC, p.id DESC) AS position FROM prints p "
        "JOIN voices v ON v.id = p.voice_id WHERE v.state = ?) WHERE position > ?)",
        (IGNORED, keep),
    )


def sweep(
    vault_root: Path, *, policy=None, now: datetime | None = None, gone: Callable[[str], bool] | None = None,
) -> dict[str, int]:
    """Delete the prints of removed recordings, expired one-recording voices, empty voices and prints that
    waited longer than `WAITING_DAYS` for a result that was never published.

    `gone` says whether the page of a Source ref was removed; by default `speaker_links.refs_gone`.
    """
    from . import speaker_links, speaker_policy

    connection = _connect(vault_root, create=False)
    if connection is None:
        return {"prints": 0, "voices": 0}
    policy = policy or speaker_policy.current()
    cutoff = (_now(now) - timedelta(days=policy.single_recording_days)).isoformat(timespec="seconds")
    waited = (_now(now) - timedelta(days=WAITING_DAYS)).isoformat(timespec="seconds")
    with closing(connection), connection:
        refs = [row[0] for row in connection.execute("SELECT DISTINCT source_ref FROM prints")]
        # Read the vault before the first delete: that takes the write lock, which `off` and the media child wait for.
        missing = speaker_links.refs_gone(vault_root, refs) if gone is None else frozenset(filter(gone, refs))
        connection.execute("DELETE FROM waiting WHERE created_at < ?", (waited,))
        removed = [ref for ref in refs if ref in missing]
        prints = 0
        for ref in removed:
            prints += connection.execute("DELETE FROM prints WHERE source_ref = ?", (ref,)).rowcount
        expired = [row[0] for row in connection.execute(
            "SELECT voice_id FROM prints GROUP BY voice_id HAVING COUNT(DISTINCT source_ref) = 1 AND MIN(created_at) < ?",
            (cutoff,),
        )]
        connection.executemany("DELETE FROM voices WHERE id = ?", [(voice_id,) for voice_id in expired])
        empty = connection.execute("DELETE FROM voices WHERE id NOT IN (SELECT voice_id FROM prints)").rowcount
    if removed or expired or empty:
        log.info("voice prints: the sweep deleted %d print(s) of removed recordings and %d voice(s)",
                 prints, len(expired) + empty)
    return {"prints": prints, "voices": len(expired) + empty}


def ignore(vault_root: Path, voice_id: str, *, policy=None) -> bool:
    """Mark the voice ignored and cap its prints; False when no such voice is stored."""
    from . import speaker_policy

    policy = policy or speaker_policy.current()
    connection = _connect(vault_root, create=False)
    if connection is None:
        return False
    with closing(connection), connection:
        changed = connection.execute("UPDATE voices SET state = ? WHERE id = ?", (IGNORED, voice_id)).rowcount
        _cap_ignored(connection, policy.ignored_prints_max)
    return bool(changed)


def forget(vault_root: Path, voice_id: str) -> int:
    """Delete the voice and its prints; the number of prints deleted."""
    connection = _connect(vault_root, create=False)
    if connection is None:
        return 0
    with closing(connection), connection:
        prints = connection.execute("DELETE FROM prints WHERE voice_id = ?", (voice_id,)).rowcount
        connection.execute("DELETE FROM voices WHERE id = ?", (voice_id,))
    return prints

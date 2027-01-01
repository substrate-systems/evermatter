"""Recurring unknown voices in the review queue, and the answers an agent may relay for the owner (design D8).

A voice that holds prints of at least `recurring_after` recordings the caller can see becomes one
`recurring_unknown_voice` item, with a few of its lines quoted with their times. Naming the voice is the owner's
"Keep a voice" action (`enroll_speaker.keep_voice`), which no MCP tool takes. An agent may relay only `not_now`,
`ignore` or `forget` (`answer`).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import extraction_parts, memory_refs, speaker_policy, voice_prints
from .cli_ops import OpError
from .semantic_segments import TIMED_LINE_RE, ts_from_match
from .vault import read_guarded_text

CATEGORY = "recurring_unknown_voice"
#: How many recordings of one voice are read for quoted lines: enough to know a voice by, however often it is heard.
QUOTED_RECORDINGS = 3
#: The owner's action that names a voice, as the terminal Home and `enroll-speaker --voice` show it.
KEEP_ACTION = 'the owner\'s "Keep a voice" action (`evermatter enroll-speaker --voice <id> <name>` or the terminal Home)'
#: The answers an agent may relay; the closed set of the operation's schema.
ANSWERS = ("not_now", "ignore", "forget")


@dataclass(frozen=True)
class Recording:
    path: str
    #: Lines of the voice quoted from the recording's transcript, each with its start time; none past the quoted ones.
    lines: tuple[str, ...]


@dataclass(frozen=True)
class Recurring:
    voice_id: str
    recordings: tuple[Recording, ...]


def _timed_lines(text: str) -> list[tuple[float, float | None, str]]:
    """`(start, next start or None, line)` of each timed line of a transcript."""
    starts = []
    for line in text.splitlines():
        timed = TIMED_LINE_RE.match(line)
        if timed is not None:
            starts.append((ts_from_match(timed), line))
    starts.sort(key=lambda item: item[0])
    return [
        (start, starts[index + 1][0] if index + 1 < len(starts) else None, line)
        for index, (start, line) in enumerate(starts)
    ]


def sample_lines(text: str, samples: tuple[tuple[float, float], ...]) -> tuple[str, ...]:
    """For each sample span, the transcript line that overlaps it most, in time order and each once."""
    lines = _timed_lines(text)
    chosen: dict[float, str] = {}
    for start, end in samples:
        best, best_overlap = None, 0.0
        for line_start, line_end, line in lines:
            overlap = min(end, line_end if line_end is not None else end) - max(start, line_start)
            if overlap > best_overlap:
                best, best_overlap = (line_start, line), overlap
        if best is not None:
            chosen[best[0]] = best[1]
    return tuple(chosen[start] for start in sorted(chosen))


def _visible_path(resolve: Callable[[str], str], ref: str, keep: Callable[[str], bool] | None) -> str | None:
    """Where the recording `ref` names is, or None when it is gone or withheld from the caller."""
    try:
        path = resolve(ref)
    except (memory_refs.ReferenceError, OSError, ValueError, RuntimeError):
        return None
    return path if keep is None or keep(path) else None


def _quoted(vault_root: Path, path: str, samples) -> Recording | None:
    """The recording at `path` with its sample lines; None when its page cannot be read."""
    page = vault_root / path
    try:
        content, _guard = read_guarded_text(vault_root, page)
        text = extraction_parts.whole_text(vault_root, page, content)
    except (OSError, UnicodeError, ValueError):
        return None
    return Recording(path=path, lines=sample_lines(text, samples))


def recurring(vault_root: Path, *, keep: Callable[[str], bool] | None = None, policy=None) -> list[Recurring]:
    """Each open voice heard in at least `recurring_after` recordings that `keep` lets the caller see.

    `keep` is the caller's walk filter (`egress.release_walk_filter`); None sees every recording. A recording the
    caller cannot see is absent, so a voice it sees too few recordings of raises nothing for it. Without the
    print join values no voice can recur, so nothing is raised.
    """
    policy = policy or speaker_policy.current()
    if not policy.join_on:
        return []
    found = []
    voices = [voice for voice in voice_prints.voices(vault_root)
              if voice.state == voice_prints.OPEN and len(voice.recordings) >= policy.recurring_after]
    resolve = _resolver(vault_root, voices)
    for voice in voices:
        recordings = heard_in(vault_root, voice, keep=keep, resolve=resolve)
        if len(recordings) >= policy.recurring_after:
            found.append(Recurring(voice.id, recordings))
    return found


def _resolver(vault_root: Path, voices) -> Callable[[str], str]:
    """Resolves the Source ref of every recording of `voices` over one identity census."""
    refs = [ref for voice in voices for ref in voice.recordings]
    try:
        return memory_refs.identifier_resolver_read_only(vault_root, refs)
    except (memory_refs.ReferenceError, OSError, ValueError, RuntimeError) as error:
        unread = error

        def refuse(_ref: str) -> str:  # each ref then counts as unresolved, and none is read alone
            raise unread

        return refuse


def heard_in(
    vault_root: Path, voice, *, keep: Callable[[str], bool] | None = None, resolve: Callable[[str], str] | None = None,
) -> tuple[Recording, ...]:
    """The recordings of `voice` that `keep` lets the caller see, oldest first. The first few quote their lines."""
    samples: dict[str, list[tuple[float, float]]] = {}
    for item in voice.prints:
        samples.setdefault(item.source_ref, []).extend(item.samples)
    resolve = resolve or _resolver(vault_root, [voice])
    heard: list[Recording] = []
    for ref in voice.recordings:
        path = _visible_path(resolve, ref, keep)
        if path is None:
            continue
        recording = _quoted(vault_root, path, tuple(samples[ref])) if len(heard) < QUOTED_RECORDINGS else Recording(path, ())
        if recording is not None:
            heard.append(recording)
    return tuple(heard)


def owner_only() -> OpError:
    return OpError(
        "VOICE_PRINTS_OWNER_ONLY",
        "Only the owner can answer for a recurring voice, so nothing changed.",
        "The owner answers from their own connection.",
    )


def _require_owner(vault_root: Path) -> None:
    from .governance import raw_protection
    from .governance.principal import effective_principal

    if not raw_protection.has_unrestricted_access(Path(vault_root), effective_principal()):
        raise owner_only()


def answer(vault_root: Path, voice: str, choice: str, *, name: str | None = None) -> dict:
    """Relay the owner's answer about the recurring voice `voice`: `not_now`, `ignore` or `forget`.

    A name is refused: naming a voice stores a stranger's voiceprint under a name, which only the owner's
    "Keep a voice" action does.
    """
    if name is not None:
        raise OpError(
            "VOICE_NAME_REFUSED",
            "A voice is never named through this operation, so nothing changed.",
            f"Tell the owner to name it with {KEEP_ACTION}. Here, answer not_now, ignore or forget.",
        )
    _require_owner(vault_root)
    if choice not in ANSWERS:
        raise OpError("INVALID_ARGUMENT", f"voice_prints.answer takes {', '.join(ANSWERS)}, not {choice!r}.",
                      "Pass not_now, ignore or forget.")
    found = voice_prints.voice(vault_root, voice)
    if found is None:
        raise OpError("VOICE_NOT_FOUND", f"No stored voice has the id {voice!r}, so nothing changed.",
                      "Take the voice id from the recurring_unknown_voice item's meta.voice.")
    if choice == "forget":
        deleted = voice_prints.forget(vault_root, voice)
        return {"outcome": "forgotten", "voice": voice, "prints_deleted": deleted,
                "summary": f"The voice's {deleted} print(s) are deleted; a later recording of it starts a new voice."}
    if choice == "ignore":
        voice_prints.ignore(vault_root, voice)
        return {"outcome": "ignored", "voice": voice,
                "summary": "The voice is ignored: it raises no review item again."}
    return _not_now(vault_root, voice)


def _not_now(vault_root: Path, voice: str) -> dict:
    from . import attention, audit, review_state

    finding = next((item for item in audit.recurring_voice_findings(vault_root) if item.meta["voice"] == voice), None)
    if finding is None:
        return {"outcome": "unchanged", "voice": voice,
                "summary": "The voice has no review item now, so nothing was put off."}
    item = attention.item_for_finding(vault_root, finding)
    if item is None:
        return {"outcome": "unchanged", "voice": voice,
                "summary": "The voice has no review item now, so nothing was put off."}
    review_state.apply_for_item(
        vault_root, item, action="dismiss", review_id=item.item_id,
        why="deferred: the owner will decide when the voice is heard again",
    )
    return {"outcome": "deferred", "voice": voice, "review_ref": item.ref,
            "summary": "The item is put off; it returns when the voice is heard in one more recording."}

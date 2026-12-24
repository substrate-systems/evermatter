"""Text that was read out of media and never applied to a page: shown, then deleted, and its job closed."""

from __future__ import annotations

import json
from collections.abc import Collection
from pathlib import Path
from typing import Any

from .. import media_jobs, onnx_asr_runtime
from . import compaction
from .progress import Progress
from .report import Outcome, stays
from .wordings import REMOVED, Wordings

PLACE = "unapplied_media_text"
_UNMARKED = "nobody marked this text"
_BATCH = 100_000


def clean(
    root: Path, wordings: Wordings, *, marked: Collection[str] = (), progress: Progress
) -> list[Outcome]:
    """Without media work there is no store of it, and nothing to clean."""
    path = media_jobs.job_store_path(root)
    if not path.exists():
        return [Outcome(PLACE, "done")]
    store = media_jobs.MediaJobStore(root)
    outcomes, changed = [], False
    for result in store.pending_results(limit=_BATCH):
        name, held = f"media:{result.job_id}", wordings.holds(result.payload)
        if name not in marked:
            if held:
                outcomes.append(stays(name, wordings.stand_in(result.payload), _UNMARKED, result.payload))
            continue
        # The job ends as failed with a reason that no recovery picks up, so it does not produce the text again.
        if store.terminalize_result(result, state=media_jobs.FAILED, error=REMOVED):
            changed = True
        else:
            outcomes.append(Outcome(name, "open", "the media worker is using this text; call again", result.payload))
    outcomes += _half_read(root, store, wordings, marked)
    outcomes += compaction.after_cut(path, PLACE, changed, progress)
    return outcomes or [Outcome(PLACE, "done")]


def _half_read(root: Path, store: media_jobs.MediaJobStore, wordings: Wordings, marked: Collection[str]) -> list[Outcome]:
    """Transcripts that a stopped job left half done. The job's recording names the file, so each job is asked."""
    outcomes = []
    for job_id, relative in _speech_jobs(store):
        records = [path for path in onnx_asr_runtime.records_of(root, relative) if path.is_file()]
        name = f"media:{job_id}"
        texts = [path.read_text("utf-8") for path in records]
        if name not in marked:
            if wordings.holds(texts):
                outcomes.append(stays(name, wordings.stand_in(texts), _UNMARKED, [_parsed(text) for text in texts]))
            continue
        # The job is closed first: while it can run again, it would write the deleted record anew.
        if not store.close_extraction(job_id, REMOVED):
            outcomes.append(Outcome(name, "open", "the recording is being read; call again when that has ended"))
            continue
        onnx_asr_runtime.discard_progress(root, relative)
    return outcomes


def _speech_jobs(store: media_jobs.MediaJobStore) -> list[tuple[int, str]]:
    conn = store._connect(readonly=True)  # noqa: SLF001
    try:
        return [(int(row[0]), str(row[1])) for row in conn.execute(
            "SELECT id, binary_rel FROM jobs WHERE do_ocr = 1 ORDER BY id")]
    finally:
        conn.close()


def _parsed(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text

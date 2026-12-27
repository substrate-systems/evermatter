"""Review probes where no queue serves the vault: they print what they observe."""

from __future__ import annotations

import threading
import time

import pytest
from test_source_backlog_projection import (
    _RECOMPUTE,
    _compile,
    _import_sources,
    _outstanding_sources,
    _write_prediction,
    _written_again,
    imported,  # noqa: F401 - a fixture
)

from evermatter import due_state, due_state_rewrites
from evermatter import find as find_module
from evermatter import vault as vault_module

pytestmark = [pytest.mark.timeout(170), pytest.mark.usefixtures("obligations_only")]

WORKER, SOURCES = "exomem-due-state-rewrites", "exomem-due-state-source-backlog"


def _join(*names):
    for name in names:
        for thread in list(threading.enumerate()):
            if thread.name == name:
                thread.join(timeout=60)


def _seen(vault, category, page):
    """The fresh served count of one family, and whether the stored projection has a row for the page."""
    due_state._SERVE_CACHE.clear()
    count = (due_state.served(vault) or {}).get("categories", {}).get(category, 0)
    return count, page in due_state.load(vault)["categories"][category]


@pytest.fixture
def background(imported, monkeypatch):  # noqa: F811
    monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
    monkeypatch.setattr("evermatter.due_state_queue.SAVE_INTERVAL_SECONDS", 0.05)
    return imported


@pytest.fixture
def held(monkeypatch):
    """The worker stops once, after it read its pages and before it merges their rows."""
    computed, resume = threading.Event(), threading.Event()
    real = due_state._entries_from_findings

    def gated(root, findings):
        out = real(root, findings)
        if threading.current_thread().name == WORKER and not computed.is_set():
            computed.set()
            resume.wait(60)
        return out

    monkeypatch.setattr(due_state, "_entries_from_findings", gated)
    yield computed, resume
    resume.set()


@pytest.mark.parametrize("refresh", [True, False])
def test_probe_a_compiled_source_comes_back(background, held, monkeypatch, refresh):
    vault, sources = background
    computed, resume = held
    if not refresh:
        monkeypatch.setattr(due_state_rewrites, "refresh", lambda *_a: None)
    _written_again(vault, sources[0], "\nText of the media step.\n")
    assert computed.wait(60) or not refresh
    _compile(vault, "Compiled claim", status="active", source=sources[0])
    _join(SOURCES)
    before = _seen(vault, "unprocessed_source", sources[0])
    resume.set()
    _join(WORKER, SOURCES)
    full = _RECOMPUTE(vault)["categories"]["unprocessed_source"]
    print("\nPROBE compiled Source, refresh", refresh, "| count, row after the note", before,
          "| at the end", _seen(vault, "unprocessed_source", sources[0]), "| full pass", (len(full), sources[0] in full))


@pytest.mark.parametrize("refresh", [True, False])
def test_probe_a_settled_prediction_comes_back(background, held, monkeypatch, refresh):
    vault, sources = background
    computed, resume = held
    if not refresh:
        monkeypatch.setattr(due_state_rewrites, "refresh", lambda *_a: None)
    page = _write_prediction(vault, sources[0])
    due_state.apply_write_delta(vault, page)
    _join(SOURCES)
    _written_again(vault, page, "\nA repaired link.\n")
    assert computed.wait(60) or not refresh
    _write_prediction(vault, sources[0], verdict="confirmed")
    due_state.apply_write_delta(vault, page)
    _join(SOURCES)
    before = _seen(vault, "prediction_window", page)
    resume.set()
    _join(WORKER, SOURCES)
    full = _RECOMPUTE(vault)["categories"]["prediction_window"]
    print("\nPROBE settled prediction, refresh", refresh, "| count, row after the edit", before,
          "| at the end", _seen(vault, "prediction_window", page), "| full pass", (len(full), page in full))


def test_probe_race_without_a_gate(background, monkeypatch):
    """The refresh starts some time before the note commits, as when files finish while a note is saved."""
    vault, _sources = background
    pages = _import_sources(vault, 90)
    due_state.refresh_after_writes(vault, [due_state.PageWrite(page) for page in pages])
    _join(SOURCES)
    real, armed = vault_module.batch_atomic_write, []

    def commit(*args, **kwargs):
        if armed:
            batch, lead = armed.pop()
            due_state_rewrites.refresh(vault, batch)
            time.sleep(lead)
        return real(*args, **kwargs)

    monkeypatch.setattr(vault_module, "batch_atomic_write", commit)
    seen, turn = {}, 0
    for lead in (0.0, 0.05, 0.1, 0.2, 0.3, 0.5):
        for _ in range(3):
            find_module.shared_resolver(vault)
            armed.append(([vault / page for page in (pages[turn], *pages[20:83])], lead))
            _compile(vault, f"Compiled claim {turn}", status="active", source=pages[turn])
            _join(WORKER, SOURCES)
            seen.setdefault(lead, []).append(_seen(vault, "unprocessed_source", pages[turn])[1])
            turn += 1
    print("\nPROBE no gate: a compiled Source has a row again, by lead in seconds", seen)


@pytest.mark.parametrize("busy", [True, False])
def test_probe_what_a_save_waits(background, busy):
    vault, sources = background
    pages = _import_sources(vault, 512)
    due_state.refresh_after_writes(vault, [due_state.PageWrite(page) for page in pages])
    find_module.shared_resolver(vault)
    _join(SOURCES)
    if busy:
        due_state_rewrites.refresh(vault, [vault / page for page in pages])
    took = []
    for _ in range(25):
        start = time.perf_counter()
        due_state.apply_write_delta(vault, sources[0])
        took.append(round(time.perf_counter() - start, 3))
        time.sleep(0.05)
        if busy and not any(thread.name == WORKER for thread in threading.enumerate()):
            break
    print("\nPROBE one page's delta beside a batch of rewritten pages", busy, "| seconds, sorted", sorted(took))

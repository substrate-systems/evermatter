"""An optional library that orders the pages of a recall's task context. Without one, nothing here runs.

``EVERMATTER_RECALL_LIBRARY``, in the service's own environment, names a shared library. No request, tool or stored page
can name one. It exports three C functions, which take and give UTF-8 JSON:

- ``char *evermatter_choice_about(size_t *size)``: ``interface`` (1), ``name`` and ``version``.
- ``char *evermatter_choice(const char *request, size_t length, size_t *size)``: the request has ``interface``,
  ``message``, ``focus``, ``vector`` and ``encoder`` (the message as the service's encoder read it, or null), ``limit``,
  ``within_ms``, and ``candidates``: each page that the recall found, in its order, then the vault's other collections,
  with ``ref``, ``title``, ``kind`` and ``shown`` (the recall would show it). The answer has ``items``, best first, each
  with the ``ref`` of a candidate and, when it goes before the pages that the message names, ``"lead": true``. Without
  items the recall keeps its own pages.
- ``void evermatter_choice_free(char *bytes, size_t size)``: frees an answer of either function above.

Calls arrive from several threads at once. The recall waits at most ``within_ms``, then goes on with its own pages.
Access is settled before the call, every reference must be one that was given, and the recall reads each page itself.

The library runs in this process with the owner's rights, and a crash in it ends the process. So the file and its folder
must belong to the user that runs the service, or to root, and nobody else may write them.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import threading
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import request_budget

log = logging.getLogger(__name__)

ENV = "EVERMATTER_RECALL_LIBRARY"
INTERFACE = 1
#: The most time that a recall waits for one call, and the least that must be left for it to start.
MOST_MS = 60
LEAST_MS = 10
#: Calls at once. A call that its recall gave up keeps its place until it ends, so a library that hangs is soon left alone.
CALLS = 8
MAX_ANSWER_BYTES = 1_000_000


class _Unusable(Exception):
    """Why the library does not answer: a closed code, never words of a request or a page."""


class Library:
    """A loaded library and what it says of itself."""

    def __init__(self, path: Path) -> None:
        if os.name == "nt":  # no owner and mode to check
            raise _Unusable("platform")
        if not path.is_absolute() or not path.is_file():
            raise _Unusable("not_a_file")
        path = path.resolve()
        for held in (path.stat(), path.parent.stat()):
            if held.st_uid not in (0, os.geteuid()) or held.st_mode & 0o022:
                raise _Unusable("writable_by_others")
        self._calls = ctypes.CDLL(str(path))
        size = ctypes.POINTER(ctypes.c_size_t)
        self._calls.evermatter_choice_about.argtypes = [size]
        self._calls.evermatter_choice.argtypes = [ctypes.c_char_p, ctypes.c_size_t, size]
        self._calls.evermatter_choice_free.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        self._calls.evermatter_choice_about.restype = self._calls.evermatter_choice.restype = ctypes.c_void_p
        self._calls.evermatter_choice_free.restype = None
        about = self._answer(self._calls.evermatter_choice_about)
        if about.get("interface") != INTERFACE:
            raise _Unusable("interface")
        self.name, self.version = str(about.get("name") or ""), str(about.get("version") or "")

    def _answer(self, call: Any, *given: Any) -> Mapping[str, Any]:
        size = ctypes.c_size_t(0)
        held = call(*given, ctypes.byref(size))
        if not held:
            raise _Unusable("no_answer")
        try:
            if size.value > MAX_ANSWER_BYTES:
                raise _Unusable("too_large")
            answer = json.loads(ctypes.string_at(held, size.value))
        except ValueError:
            raise _Unusable("not_json") from None
        finally:
            self._calls.evermatter_choice_free(held, size)
        if not isinstance(answer, dict):
            raise _Unusable("not_json")
        return answer

    def choose(self, request: Mapping[str, Any]) -> list[tuple[str, bool]]:
        """The references that the library picks, best first, and whether each goes before the recall's own first pages.

        Each is one of the request's candidates, once."""
        sent = json.dumps(request, ensure_ascii=False).encode("utf-8", "replace")
        answer = self._answer(self._calls.evermatter_choice, sent, len(sent))
        given_items = answer.get("items", [])
        if not isinstance(given_items, list):
            raise _Unusable("malformed")
        if not given_items:
            raise _Unusable("declined")
        try:
            items = [(item["ref"], item.get("lead") is True) for item in given_items]
        except (TypeError, KeyError, AttributeError):
            raise _Unusable("malformed") from None
        picked = [ref for ref, _lead in items]
        if not all(isinstance(ref, str) for ref in picked):
            raise _Unusable("malformed")
        given = {candidate["ref"] for candidate in request["candidates"]}
        if len(set(picked)) != len(picked) or not given.issuperset(picked):
            raise _Unusable("unknown_reference")
        return items


_lock = threading.Lock()
_slots = threading.BoundedSemaphore(CALLS)
_loaded: tuple[str, Library | None] | None = None
#: How each recall since the start ended: ``used``, or the code for which it kept its own pages.
outcomes: Counter[str] = Counter()
_counting = threading.Lock()


def named() -> str:
    """The path that the service was given, or an empty text."""
    return os.environ.get(ENV, "").strip()


def library() -> Library | None:
    """The named library, loaded once for each path. None without one, and when it cannot be used."""
    global _loaded
    path = named()
    if not path:
        return None
    with _lock:
        if _loaded is None or _loaded[0] != path:
            try:
                _loaded = path, Library(Path(path))
                log.info("recall library loaded: %s %s", _loaded[1].name, _loaded[1].version)
            except Exception as error:  # noqa: BLE001 - an optional library never fails a recall
                why = error if isinstance(error, _Unusable) else type(error).__name__
                log.warning("recall library not used: %s", why)
                _loaded = path, None
        return _loaded[1]


def _count(code: str) -> None:
    with _counting:
        outcomes[code] += 1
        first = outcomes[code] == 1
    if first and code not in ("used", "declined"):
        log.warning("recall library: a recall kept its own pages: %s", code)


def pick(
    *, message: str, focus: str, vector: Sequence[float] | None, encoder: str | None,
    candidates: Sequence[Mapping[str, Any]], limit: int, left_ms: float,
) -> list[tuple[str, bool]] | None:
    """The references to show, each with whether it leads, or None to keep the recall's own.

    ``candidates`` are in the recall's own order. ``vector`` is the message as the encoder ``encoder`` read it, when the
    recall has one.
    """
    if not named():
        return None
    within = min(MOST_MS, int(left_ms))
    if within < LEAST_MS:
        _count("no_time")
        return None
    request = {
        "interface": INTERFACE, "message": message, "focus": focus,
        "vector": None if vector is None else [float(value) for value in vector], "encoder": encoder,
        "candidates": list(candidates), "limit": limit, "within_ms": within,
    }
    until = time.monotonic() + within / 1000

    def choose() -> list[tuple[str, bool]]:
        loaded = library()  # the first load counts against this recall's wait too
        if loaded is None:
            raise _Unusable("not_loaded")
        return loaded.choose(request)

    try:
        picked = request_budget.bounded_blocking_call(
            choose, remaining=lambda: until - time.monotonic(), slots=_slots, wait_for_slot=False,
            thread_name="recall-library")
    except _Unusable as error:
        _count(str(error))
        return None
    except request_budget.BlockingCallTimeout as error:
        _count("busy" if error.phase == "slot" else "too_slow")
        return None
    except Exception:  # noqa: BLE001 - an optional library never fails a recall
        _count("failed")
        return None
    _count("used")
    return picked[:limit]

"""What a recall gives out only once, held back until its caller gets the reply.

The stages of a recall and its terminal filter put their steps in here instead of giving out at once. The connector runs
them after the release (`command_surface`): first what must be in the packet before it is fitted to the caller's size,
and after the fit the records of what the reply still holds. A recall that failed, or that its caller left, runs none.

Only the connector holds a queue. A door without one gives out where the steps are made.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

Step = Callable[[dict[str, Any]], None]
Observe = Callable[[Any, BaseException | None], None]


class Queue:
    """The steps of one recall, each under the name of the packet's field that it answers for."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        """Start again: a recall may compile twice, and only the last packet is given out."""
        self._attach: dict[str, Step] = {}
        self._record: dict[str, Step] = {}
        self._observe: Observe | None = None

    def hold(self, name: str, record: Step, *, attach: Step | None = None) -> None:
        """Keep the step that records the delivery of `name`. It takes the field out of the packet when it cannot.

        It also runs on a packet that lost the field, because some steps count the recall itself.
        """
        self._record[name] = record
        if attach is not None:
            self._attach[name] = attach

    def observe(self, observe: Observe) -> None:
        """Keep the step that logs how the recall ended."""
        self._observe = observe

    def release(self, packet: Any) -> None:
        """Complete the released packet, and log it."""
        if self._attach and isinstance(packet, dict):
            for step in self._attach.values():
                step(packet)
            _measure(packet)
        self._log(packet, None)

    def record(self, packet: dict[str, Any], reply: dict[str, Any] | None = None) -> None:
        """Record what the reply holds of `packet`. `reply` is the form that the caller gets, when it is another one."""
        if reply is not None:
            for name in self._record:
                if name not in reply:
                    packet.pop(name, None)
        held = set(packet)
        for step in self._record.values():
            step(packet)
        if self._record:
            _measure(packet)
        if reply is not None:
            for name in held.difference(packet):
                reply.pop(name, None)

    def withhold(self) -> None:
        """The packet is not given out: drop its steps, and still log how the recall ends."""
        self._attach, self._record = {}, {}

    def drop(self, failure: BaseException) -> None:
        """The recall failed, or its caller left: give out nothing, and log the failure once."""
        self.withhold()
        self._log(None, failure)

    def _log(self, packet: Any, failure: BaseException | None) -> None:
        observe, self._observe = self._observe, None
        if observe is not None:
            observe(packet, failure)


def _measure(packet: dict[str, Any]) -> None:
    from .context_views import serialized_chars

    if "map" in packet and isinstance(packet.get("budget"), dict):
        packet["budget"]["serialized_chars"] = serialized_chars(packet)


_QUEUE: ContextVar[Queue | None] = ContextVar("evermatter_recall_delivery", default=None)


@contextmanager
def held(active: bool = True) -> Iterator[Queue]:
    """Hold back what this call gives out once. The caller releases and records the queue, or drops it."""
    queue = Queue()
    token = _QUEUE.set(queue if active else None)
    try:
        yield queue
    finally:
        _QUEUE.reset(token)


def holding() -> Queue | None:
    """The queue of this call, or None when nothing runs after its release."""
    return _QUEUE.get()

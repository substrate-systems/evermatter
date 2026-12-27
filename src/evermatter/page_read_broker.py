"""The Cloud broker's reads of public pages (`read-public-pages-through-one-door`, D6 and D7).

A cell asks for one read, or for what its account used, under a grant that the gateway signed for its tenant. The broker holds the supplier key and
the ledger of what each tenant used, so no cell can spend without a grant or for another tenant. `admit` is the one
place that turns a grant into an account. The broker keeps no reply and no list of what was read, and logs neither.

The operation is off until the deployment names a settings file. A settings file that cannot be used, or a missing key,
pauses the reads and leaves the broker's other operations alone.

`python -m evermatter.page_read_broker` lists the reads that closed because one cost more than its price, and with the
name of one it opens that one again.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import jwt

from . import client_artifacts as artifacts
from . import public_page_reads, public_pages
from .acquisition_broker import STATUS_OF_CAUSE, UsedGrants, refusal
from .cloud_artifact_transport import (
    CAUSE_KEY,
    GRANT_AUDIENCE,
    READ_PAGE_OPERATION,
    READ_PAGE_WINDOW_SECONDS,
)
from .page_read_spending import REFUSALS, Limits, OperatorState, PageReader
from .supplier_credit_ledger import CreditLedgerUnavailable, SupplierCreditLedger

if TYPE_CHECKING:
    from .artifact_broker import ArtifactBroker

_log = logging.getLogger(__name__)

#: The settings file. Without this name the broker has no such operation.
SETTINGS_ENV = "EVERMATTER_ARTIFACT_BROKER_PAGE_READS"
LEDGER_ENV = "EVERMATTER_ARTIFACT_BROKER_PAGE_READS_LEDGER"
#: How often the settings file is read again and the balance is asked for when it is due.
REFRESH_SECONDS = 60
READS_AT_ONCE = 16
#: The gateway lets one tenant make this many calls at once. Half of the reads stay free for the others.
READS_AT_ONCE_AN_ACCOUNT = 8
USED_GRANTS = 16_384
_CLAIMS = {"v", "aud", "sub", "op", "tenant_sha256", "jti", "issued_ms", "exp"}
#: How far the gateway's clock may be ahead.
_AHEAD_MS = 1000
_SEND_SECONDS = 60.0
_BLOCK = 64 * 1024
_NOT_OPEN = "This read is not open here. Nothing was counted. Other reads still work."


@dataclass(frozen=True, slots=True)
class Settings:
    """The operator's file: `cell_ids` or `all_cells`, and `limits` with the names of `Limits`."""

    cell_ids: frozenset[str]
    all_cells: bool
    limits: Limits

    @classmethod
    def load(cls, path: Path) -> Settings:
        """Raises `ValueError` or `OSError` when the file cannot be used. No limit can be switched off in it."""
        given = json.loads(path.read_bytes())
        if not isinstance(given, dict) or set(given) - {"cell_ids", "all_cells", "limits"}:
            raise ValueError("the file holds cell_ids, all_cells and limits only")
        cells, every, limits = given.get("cell_ids", []), given.get("all_cells", False), given.get("limits", {})
        if not isinstance(cells, list) or not all(isinstance(cell, str) and cell for cell in cells) or type(every) is not bool:
            raise ValueError("cell_ids is a list of names and all_cells is true or false")
        if not isinstance(limits, dict) or None in limits.values() or set(limits) - set(Limits.__dataclass_fields__):
            raise ValueError("limits holds a whole number for each limit that it names")
        return cls(frozenset(cells), every, Limits(**{"accounts": len(set(cells)), **limits}))


class PageReadBroker:
    """The `read_page` half of the artifact broker. Its counts of calls belong to the broker's event loop."""

    def __init__(self, broker: ArtifactBroker) -> None:
        self.broker = broker
        path = os.environ.get(SETTINGS_ENV, "").strip()
        #: Whether this deployment has the operation at all.
        self.offered = bool(path)
        self._path = Path(path)
        self._settings: Settings | None = None
        self._reader: PageReader | None = None
        self._state: OperatorState | None = None
        self._trouble: str | None = None
        self.grants = UsedGrants(USED_GRANTS)
        self._active: dict[str, int] = {}
        self.executor = ThreadPoolExecutor(max_workers=READS_AT_ONCE, thread_name_prefix="page-read")

    # ----- settings, balance and state

    async def keep_fresh(self) -> None:
        """Runs from the start of the broker until its end."""
        while True:
            await asyncio.to_thread(self.refresh)
            await asyncio.sleep(REFRESH_SECONDS)

    def refresh(self) -> None:
        """Take the settings, the balance when it is due, and what the operator's alerts read."""
        trouble = state = None
        try:
            settings = Settings.load(self._path)
            if self._reader is None:
                self._reader = PageReader(
                    public_pages.supplier(), os.environ.get(public_pages.KEY_ENV, "").strip(),
                    Path(os.environ[LEDGER_ENV]), settings.limits, reads_at_once=READS_AT_ONCE)
            self._reader.limits = settings.limits
            self._settings = settings
            self._reader.check_balance()
            state = self._reader.operator_state()
        except CreditLedgerUnavailable as error:
            # The ledger itself refuses each read meanwhile.
            trouble = str(error)
        except Exception as error:  # noqa: BLE001 - whatever is wrong, reads pause and the file transport goes on
            self._settings = None
            # No error up to here can hold the key or anything of a read.
            trouble = f"the settings or the key cannot be used ({type(error).__name__}: {error})"
        self._state = state
        if trouble != self._trouble:
            _log.error("public page reads are paused: %s", trouble) if trouble else _log.warning("public page reads work again")
            self._trouble = trouble

    # ----- admission

    def admit(self, grant: str) -> str:
        """Use up a grant, and return the account that it opens for one read: the digest of its tenant.

        Every read passes here, and nothing else names an account. Raises a refusal, or busy, or restarted.
        """
        try:
            claims = self.broker._verify_grant(grant, _CLAIMS)
            now_ms = int(time.time() * 1000)
            issued, expiry, cell, account, jti = (claims[name] for name in ("issued_ms", "exp", "sub", "tenant_sha256", "jti"))
            if (
                set(claims) != _CLAIMS
                or type(claims["v"]) is not int
                or claims["v"] != 1
                or claims["aud"] != GRANT_AUDIENCE
                or claims["op"] != READ_PAGE_OPERATION
                or not isinstance(cell, str)
                or not cell
                or type(issued) is not int
                or type(expiry) is not int
                or issued > now_ms + _AHEAD_MS
                or not now_ms // 1000 < expiry <= issued // 1000 + READ_PAGE_WINDOW_SECONDS
                or re.fullmatch(r"[0-9a-f]{64}", account) is None
                or str(uuid.UUID(jti)) != jti
            ):
                raise refusal()
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, KeyError, AttributeError) as error:
            raise refusal() from error
        if issued < self.broker.started_ms + _AHEAD_MS:
            # The broker before this one may have used it. That one took no grant from further ahead of its clock.
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "the broker restarted", cause="restarted")
        settings = self._settings
        if settings is None or not (settings.all_cells or cell in settings.cell_ids):
            raise refusal()
        if sum(self._active.values()) >= READS_AT_ONCE or self._active.get(account, 0) >= READS_AT_ONCE_AN_ACCOUNT:
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "too many reads are on their way", cause="busy")
        # No await between the checks and the claim: all of this state belongs to one event loop.
        self.grants.claim(jti, expiry, now_ms // 1000)
        return account

    # ----- the request

    async def serve(self, scope, receive, send) -> None:
        try:
            body = await self.broker._body(scope, receive)
            name, options = body.get("read"), body.get("options")
            # An empty body asks what the account used, for a reply that the cell keeps. It reads nothing and costs nothing.
            if body and (set(body) != {"read", "options"} or not isinstance(name, str) or not isinstance(options, dict)):
                raise refusal()
            if self._settings is None and self._trouble:
                await self._send(send, 200, json.dumps({"refused": REFUSALS["paused"]}).encode())
                return
            account = self.admit(self.broker._bearer(scope))
        except (artifacts.SafeFetchError, UnicodeError, TimeoutError) as error:
            cause = error.cause if isinstance(error, artifacts.SafeFetchError) else None
            await self._send(send, STATUS_OF_CAUSE.get(cause, 403), json.dumps({"code": "SAFE_FETCH_FAILED", CAUSE_KEY: cause}).encode())
            return
        self._active[account] = self._active.get(account, 0) + 1
        try:
            # A cell that hangs up does not stop the read: its charge must still be settled.
            work = functools.partial(self._read, account, name, options) if body else functools.partial(self._used, account)
            answer = await asyncio.get_running_loop().run_in_executor(self.executor, work)
        finally:
            self._active[account] -= 1
            if not self._active[account]:
                del self._active[account]
        await self._send(send, 200, answer)

    def _used(self, account: str) -> bytes:
        try:
            used, allowance = self._reader.usage(account)
        except CreditLedgerUnavailable:
            return json.dumps({"refused": REFUSALS["paused"]}).encode()
        return json.dumps({"used": used, "allowance": allowance}).encode()

    def _read(self, account: str, name: str, options: Mapping[str, object]) -> bytes:
        """Check the read against the broker's own copy of the reviewed file, then do it.

        What went wrong is logged by its type alone, because an error's text can hold an address.
        """
        read = public_page_reads.reads().get(name)
        try:
            if read is None or not read.open:
                raise ValueError
            given = public_page_reads.checked(read, options)
        except ValueError:
            # The cell checked the same, so its copy of the file differs from this one.
            _log.warning("a public page read was refused, because it does not fit the file of the broker")
            return json.dumps({"refused": _NOT_OPEN}).encode()
        try:
            return json.dumps(public_pages.answer(self._reader, account, read, given)).encode()
        except Exception as error:  # noqa: BLE001 - the read may be paid for, so its loss is told and not a server error
            _log.error("the reply of a public page read could not be passed on (%s)", type(error).__name__)
            return json.dumps({"refused": REFUSALS["broken_off"]}).encode()

    async def _send(self, send, status: int, payload: bytes) -> None:
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())]
        try:
            async with asyncio.timeout(_SEND_SECONDS):
                await send({"type": "http.response.start", "status": status, "headers": headers})
                for at in range(0, len(payload), _BLOCK):
                    await send({"type": "http.response.body", "body": payload[at:at + _BLOCK], "more_body": at + _BLOCK < len(payload)})
        except (TimeoutError, OSError):
            _log.warning("a cell did not take the reply of its public page read")

    # ----- metrics

    def metrics(self) -> bytes:
        """`OperatorState` as Prometheus text, for the alerts. It names no account."""
        if not self.offered:
            return b""
        state = self._state
        figures: dict[str, float | None] = {"working": int(state is not None)}
        lines = []
        if state is not None:
            figures |= {
                "balance": state.balance, "balance_taken_at": state.balance_taken_at, "credits_a_day": state.credits_a_day,
                "credits_to_buy": state.buy, "refused_status": state.refused or 0}
            lines += [f'evermatter_artifact_broker_page_reads_alert{{kind="{state.alert}"}} 1'] if state.alert else []
            lines += [f'evermatter_artifact_broker_page_reads_closed{{read="{name}"}} {charged}' for name, charged in state.closed_reads.items()]
        lines += [f"evermatter_artifact_broker_page_reads_{name} {value}" for name, value in figures.items() if value is not None]
        return ("\n".join(lines) + "\n").encode()


def main(arguments: list[str]) -> int:
    """List the closed reads, or open the one that is named. It needs no restart and touches no count."""
    ledger = SupplierCreditLedger(Path(os.environ[LEDGER_ENV]))
    closed = ledger.view(days=1, now=time.time()).closed_reads
    if not arguments:
        print("\n".join(f"{name} cost {charged} credits" for name, charged in closed.items()) or "No read is closed.")
        return 0
    if len(arguments) > 1 or arguments[0] not in closed:
        print("Name one of the closed reads, as this command lists them without a name.", file=sys.stderr)
        return 2
    ledger.reopen(arguments[0])
    print(f"{arguments[0]} is open again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

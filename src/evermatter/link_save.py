"""`evermatter save <link>`: fetch the media behind a link on this device and keep it as a Source.

The device resolves and downloads with yt-dlp, using the person's own browser login when asked. The service
receives the file through a held upload, the link record and the caption transcript, and never a cookie or a
signed media address. Every failure reduces to a closed code that names what to change; no resolver message is
printed, logged or stored, because those messages can embed signed addresses.

This module needs the optional extra `evermatter[link]` (yt-dlp and PyAV); `__main__` names the install when it is absent.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import datetime as dt
import hashlib
import io
import json
import math
import os
import shutil
import threading
import time
import types
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import av
import yt_dlp
from fastmcp import Client
from yt_dlp.cookies import SUPPORTED_BROWSERS
from yt_dlp.extractor import gen_extractor_classes
from yt_dlp.utils import DownloadCancelled

from . import (
    agent_refusal,
    cli_sign_in,
    client_artifacts,
    client_config,
    document_forms,
    duplicates,
    held_uploads,
    link_discussion,
    link_providers,
    link_resolver,
    media_open,
    preserve,
    private_json,
    query_data,
    request_size,
    serving_vault,
    upload_sessions,
)
from .link_resolver import _FIXES, RESOLVE_TIMEOUT_SECONDS, LinkSaveError
from .state_paths import state_store_root


def _transcript(subtitle_path: Path | None) -> tuple[str | None, str | None]:
    """The timed lines of a WebVTT track, or why there are none."""
    return link_resolver.transcript_from_file(subtitle_path, max_chars=client_artifacts.MAX_TRANSCRIPTION_CHARS)


#: A download below this rate, after the grace period, is aborted like the service's own pull rule.
MIN_BYTES_PER_SECOND = 256 * 1024
GRACE_SECONDS = 30
#: An estimate from bitrate times duration is rounded up by this factor before it is compared with the cap.
SIZE_MARGIN = 1.2
#: A resumable upload session expires this long after its last accepted part, so a saved ticket older than this is
#: not tried; a fresh one replaces it.
_TICKET_MAX_AGE_SECONDS = upload_sessions.TTL_SECONDS
#: A saved handle is reused only with this much of its hold left, so the save has time to redeem it.
_HOLD_MARGIN_SECONDS = 120
#: The largest arguments that go with a call; the rest of one request is for what the client writes around them.
_MAX_ARGUMENT_BYTES = request_size.MAX_REQUEST_BYTES - 64 * 1024
#: How a service refuses a text that it does not take: an earlier release by its type check, any release by its own limit.
#: Both come before anything is stored.
_TEXT_REFUSED = ("INVALID_ARGUMENT", "INVALID_PRESERVE")
#: The file in a link's cache folder that says a browser login fetched its bytes.
_LOGIN_MARKER = "fetched-with-login"


class _Abort(DownloadCancelled):
    """Raised inside a progress hook to stop a download with a closed code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(slots=True)
class Outcome:
    """What a run did: the first output line, then diagnostics."""

    summary: str
    diagnostics: list[str]
    ok: bool = True


# --- Policy and the canonical address -------------------------------------------------------------


def find_extractor(url: str) -> Any | None:
    """The resolver's own URL match, with no network: the first suitable extractor that is not the catch-all."""
    for extractor in gen_extractor_classes():
        # `Generic` accepts every URL and fetches the page, so it is never a provider match.
        if extractor.ie_key() != "Generic" and extractor.suitable(url):
            return extractor
    return None


def _valid_link(link: str) -> str:
    try:
        parts = urlsplit(link)
        hostname = parts.hostname
    except ValueError:  # a malformed address, such as an unclosed IPv6 bracket
        raise LinkSaveError("LINK_INVALID") from None
    if (
        parts.scheme not in ("http", "https")
        or not hostname
        or any(c.isspace() or ord(c) < 32 for c in link)
    ):
        raise LinkSaveError("LINK_INVALID")
    return link


def _browser_option(browser: str | None) -> tuple[str, str | None, None, None] | None:
    if not browser:
        return None
    name, _, profile = browser.partition(":")
    if name.lower() not in SUPPORTED_BROWSERS:
        raise LinkSaveError("BROWSER_UNSUPPORTED")
    return (name.lower(), profile or None, None, None)


# --- Resolve ----------------------------------------------------------------------------------------


def _run_with_timeout(work: Callable[[], Any], seconds: int) -> Any:
    """Run blocking resolver work with a hard time limit; a daemon thread cannot hold the process open."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = work()
        except BaseException as error:  # noqa: BLE001 - carried to the caller, which maps it to a closed code
            box["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise LinkSaveError("RESOLVE_TIMEOUT")
    if "error" in box:
        raise box["error"]
    return box["value"]


# --- Format choice and download ---------------------------------------------------------------------


def _estimate_bytes(fmt: dict[str, Any], duration: float | None) -> float | None:
    size = fmt.get("filesize") or fmt.get("filesize_approx")
    if size:
        return float(size)
    if fmt.get("tbr") and duration:
        return float(fmt["tbr"]) * 1000 / 8 * float(duration)
    return None


def _selector(cap: int, duration: float | None, refusal: dict[str, str]):
    """A yt-dlp format callable: the best single format that carries audio and fits the cap, with no merge.

    A post that has video must give one file with both: its audio stream alone would be saved as if it were the post.
    """

    def select(context: dict[str, Any]):
        formats = context["formats"]
        has_video = any(f.get("vcodec") != "none" for f in formats)
        single = [
            f
            for f in formats
            if f.get("acodec") != "none" and (f.get("vcodec") != "none" or not has_video)
        ]
        if not single:
            refusal["code"] = "NO_SINGLE_FILE_FORMAT"
            return
        fitting = [
            f
            for f in single
            if (e := _estimate_bytes(f, duration)) is None or e * SIZE_MARGIN <= cap
        ]
        if not fitting:
            refusal["code"] = "TOO_LARGE"
            return
        yield fitting[-1]  # yt-dlp sorts worst to best

    return select


class _Pace:
    """The progress hook: it counts bytes against the cap and the rate, and aborts with a closed code."""

    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.first: tuple[float, int] | None = None

    def __call__(self, event: dict[str, Any]) -> None:
        if event.get("status") != "downloading":
            return
        done = int(event.get("downloaded_bytes") or 0)
        if done > self.cap:
            raise _Abort("TOO_LARGE")
        now = time.monotonic()
        if self.first is None:
            self.first = (now, done)
        elapsed = now - self.first[0]
        if elapsed > GRACE_SECONDS and (done - self.first[1]) / elapsed < MIN_BYTES_PER_SECOND:
            raise _Abort("DOWNLOAD_TOO_SLOW")


def _caption_language(info: dict[str, Any]) -> str | None:
    """The first publisher caption track in WebVTT. Automatic captions are never read."""
    for language, tracks in (info.get("subtitles") or {}).items():
        # `live_chat` is yt-dlp's own token for a stream's chat replay, which is not a caption track.
        if language != "live_chat" and any(track.get("ext") == "vtt" for track in tracks or ()):
            return language
    return None


def _download(
    raw: dict[str, Any], directory: Path, cap: int, cookies: tuple | None
) -> tuple[dict[str, Any], str | None]:
    """Download the chosen format into `directory`. Returns the result and the caption language it requested."""
    if not raw.get("formats") and not raw.get("url"):
        raise LinkSaveError("NO_MEDIA")
    refusal: dict[str, str] = {}
    language = _caption_language(raw)
    options: dict[str, Any] = {
        "outtmpl": str(directory / "media.%(ext)s"),
        "continuedl": True,
        "overwrites": False,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "format": _selector(cap, raw.get("duration"), refusal),
        "progress_hooks": [_Pace(cap)],
        **(
            {"writesubtitles": True, "subtitleslangs": [language], "subtitlesformat": "vtt"}
            if language
            else {}
        ),
    }
    ydl = link_resolver.new_downloader(options, cookies)
    try:
        result = ydl.process_ie_result(copy.deepcopy(raw), download=True)
    except _Abort as stopped:
        if stopped.code == "TOO_LARGE":
            for partial in directory.glob("media.*"):
                partial.unlink(missing_ok=True)
        raise LinkSaveError(stopped.code) from stopped
    except yt_dlp.utils.YoutubeDLError as error:
        raise LinkSaveError(refusal.get("code", "DOWNLOAD_FAILED")) from error
    if refusal:
        raise LinkSaveError(refusal["code"])
    return result, language


# --- Container, transcript, record ---------------------------------------------------------------------


def _is_transport_stream(path: Path) -> bool:
    """MPEG transport stream packets are 188 bytes and each starts with the sync byte 0x47."""
    with path.open("rb") as stream:
        head = stream.read(188 * 3 + 1)
    return len(head) > 188 * 2 and head[0] == head[188] == head[376] == 0x47


def _remux_to_mp4(source: Path, target: Path) -> None:
    """Copy every audio and video stream into MP4 without re-encoding."""
    with media_open.open_media(source) as incoming, av.open(str(target), "w", format="mp4") as outgoing:
        mapping = {}
        for stream in incoming.streams:
            if stream.type in ("video", "audio"):
                # PyAV renamed this call in 14; the extra allows both ranges.
                add = getattr(outgoing, "add_stream_from_template", None)
                mapping[stream.index] = add(stream) if add else outgoing.add_stream(template=stream)
        for packet in incoming.demux(*[s for s in incoming.streams if s.index in mapping]):
            if packet.dts is not None:
                packet.stream = mapping[packet.stream.index]
                outgoing.mux(packet)


def _settle_container(downloaded: Path, directory: Path, name: str) -> tuple[Path, str, str]:
    """The file to send, its upload name and its type. A transport stream is remuxed; if that fails it keeps its true type."""
    if not _is_transport_stream(downloaded):
        return downloaded, f"{name}{downloaded.suffix}", _mime(downloaded.suffix)
    target = directory / "media.remuxed.mp4"
    try:
        _remux_to_mp4(downloaded, target)
        if target.stat().st_size > 0:
            return target, f"{name}.mp4", "video/mp4"
    except Exception:  # noqa: BLE001 - PyAV raises many types; any failure falls back to the true type
        pass
    target.unlink(missing_ok=True)
    return downloaded, f"{name}.ts", "video/mp2t"


def _mime(suffix: str) -> str:
    import mimetypes

    return mimetypes.types_map.get(suffix.lower(), "application/octet-stream")


# --- The run ------------------------------------------------------------------------------------------------


def _cache_path(canonical: str) -> Path:
    return state_store_root() / "link-save" / hashlib.sha256(canonical.encode()).hexdigest()[:20]


def _cache_directory(canonical: str) -> Path:
    """One private folder per link: downloads, the upload ticket and the held handle live here until the save is confirmed."""
    directory = _cache_path(canonical)
    directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.parent.chmod(0o700)
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    return directory


def _discard_cache(canonical: str) -> None:
    """Delete an earlier run's cached download, ticket and handle for this link."""
    shutil.rmtree(_cache_path(canonical), ignore_errors=True)


def _body(result: Any) -> dict[str, Any]:
    """A tool reply's structured body, with the `result` wrapper some tools add removed."""
    body = result.structured_content
    if isinstance(body, dict) and set(body) == {"result"} and isinstance(body["result"], dict):
        body = body["result"]
    return body if isinstance(body, dict) else {}


#: The most characters that the text of a fault prints.
_FAULT_CHARS = 400


class _Refused(LinkSaveError):
    """The service refused one request. `code` is the command's, `service_code` and `reason` are the service's own.

    The service's own refusal stays whole, because its way on stands at its end. Only `text`, which an answer without
    a structured refusal gave, keeps a bound: it can be the text of a fault.
    """

    def __init__(self, what: str, refusal: object = None, *, text: str = "") -> None:
        detail = refusal if isinstance(refusal, dict) else {"message": refusal or text}
        self.service_code = detail.get("code")
        # The service ends a refused write with the fate of that write, then the agents' rule for a failed write;
        # the caller says what became of the whole save, to the person, so both go.
        # A producer's `user_summary` is written for the person; its `message` may carry rules for an agent.
        reason = str(detail.get("user_summary") or detail.get("message") or "").strip()
        reason = reason.removesuffix(serving_vault.FAILED_WRITE_RULE).strip()
        reason = reason.removesuffix(agent_refusal.NOTHING_SAVED).strip()
        # The reply comes from whichever service the command reached, so it prints as one line with no terminal control.
        most = len(reason) if refusal else _FAULT_CHARS
        self.reason = (link_resolver.line(reason, most) or "").rstrip(".") or "it gave no reason"
        found = detail.get("primary")
        if isinstance(found, dict):
            # A read-only vault names the one that takes writes; the person can point the command there. The service's
            # own rules for a label and an address bound both here too.
            label = serving_vault.valid_label(found.get("label") if isinstance(found.get("label"), str) else None)
            address = serving_vault.valid_address(found.get("address") if isinstance(found.get("address"), str) else None)
            if label and address:
                self.reason += f"; {label} at {address} takes saves instead"
        # `retry` names a wait only when the same call can succeed later, as for a busy store.
        wait = detail["retry"].get("after_s") if isinstance(detail.get("retry"), dict) else None
        # Only a number is a wait; the same rule keeps the line free of whatever else a reply puts there.
        seconds = float(wait) if isinstance(wait, (int, float)) and not isinstance(wait, bool) and abs(wait) < 1e300 else None
        # A finite positive wait only: an integer past the float range or an infinite one is no wait a person can keep.
        again = f"; run the command again in {seconds:g} seconds" if seconds and math.isfinite(seconds) and seconds > 0 else ""
        super().__init__("SAVE_REFUSED", f"the service refused {what}: {self.reason}{again}")


async def _call(client: Client, tool: str, arguments: dict[str, Any], what: str) -> dict[str, Any]:
    """One tool call. `what` names the request for the person.

    A coded refusal comes back as a reply body, not a protocol error, so it is read here for every caller.
    """
    result = await client.call_tool(tool, arguments, raise_on_error=False)
    body = _body(result)
    if body.get("error") is not None:
        raise _Refused(what, body["error"])
    if result.is_error:
        raise _Refused(what, text=" ".join(getattr(block, "text", "") for block in result.content))
    return body


def _unconfirmed(what: str, stored: dict[str, Any]) -> LinkSaveError:
    """The service answered, but its receipt does not show the one file as stored; its reason is passed on when it gave one."""
    if stored.get("reason"):
        return _Refused(what, stored["reason"])
    return LinkSaveError("SAVE_REFUSED", f"the service did not confirm {what}; run the command again")


def _title_for(url: str) -> str:
    parts = urlsplit(url)
    return link_resolver.line(f"Link {parts.hostname}{parts.path}".rstrip("/")) or "Saved link"


async def run(
    link: str,
    *,
    note: str = "",
    browser: str | None = None,
    service: str | None = None,
    client_factory: Callable[[str], Client] | None = None,
    upload_transport=None,
) -> Outcome:
    """Save one link. `client_factory` and `upload_transport` let a test reach an in-process service."""
    link = _valid_link(link)
    cookies = _browser_option(browser)
    extractor = find_extractor(link)
    key = extractor.ie_key() if extractor else None
    keeps_original = link_providers.keeps(key) == "original"
    provider_id = extractor.get_temp_id(link) if extractor else None
    canonical = (link_providers.canonical_url(key, provider_id) if keeps_original else None) or link

    try:
        # The same canonical address that sign-in and sign-out key the token by, so all three reach one endpoint.
        mcp_url = client_config.normalize_mcp_url(service or cli_sign_in.registered_service_url())
    except ValueError as error:
        raise LinkSaveError(
            "SERVICE_UNREACHABLE", f"--service is not a usable address: {error}"
        ) from None
    factory = client_factory or (lambda url: Client(url, auth=cli_sign_in.oauth(url), timeout=120))
    async with factory(mcp_url) as client:
        notes: list[str] = []
        found = await _pre_check(client, canonical, None, notes)
        if found.get("state") == "found":
            # Only a Source that holds the content stops the download; a service older than this
            # change sends no `holds_content`, and a missing field keeps the old stop.
            holding = next((s for s in found.get("sources", []) if s.get("holds_content", True)), None)
            if holding is not None:
                _discard_cache(
                    canonical
                )  # an earlier interrupted run's download is not needed any more
                return Outcome(
                    f"Already saved: {holding.get('title') or canonical} is a Source here; nothing was downloaded.",
                    [f"source: {holding.get('path')}", f"address: {found.get('url')}"],
                )
        if found.get("state") == "unknown":
            notes.append("the service could not say whether this link is saved; the save continues")
        if not keeps_original:
            text = f"{link}\n\n{note}".strip()
            saved = await _call(
                client,
                "save_source",
                {
                    "title": _title_for(link),
                    "source_kind": link_providers.source_kind(key),
                    "content": text,
                    "url": link,
                    "document_form": document_forms.CITATION_RECORD,
                    "detail": "full",
                },
                "the link and your note",
            )
            where = ((saved.get("diagnostics") or {}).get("source") or {}).get("path")
            return Outcome(
                "Saved: the link and your note are kept as a text Source; no media was downloaded.",
                [*([f"source: {where}"] if where else []), *notes],
            )
        cap = int(found.get("max_upload_bytes") or upload_sessions.max_bytes_from_env())
        return await _save_original(
            client, link, key, provider_id, canonical, note, cookies, cap, notes, upload_transport
        )


async def _save_original(
    client, link, key, provider_id, canonical, note, cookies, cap, notes, upload_transport
) -> Outcome:
    directory = _cache_directory(canonical)
    previous_umask = os.umask(0o077)  # every file yt-dlp, PyAV and this module write is 0600
    try:
        handle = private_json.read_object(directory / "handle.json")
        if (
            handle is None
            or not _still_held(handle)
            or private_json.read_object(directory / "record.json") is None
        ):
            try:
                raw = await asyncio.to_thread(
                    _run_with_timeout, lambda: link_resolver.resolve(link, key, cookies), RESOLVE_TIMEOUT_SECONDS
                )
            except LinkSaveError:
                raise
            except Exception:  # noqa: BLE001 - extractors raise many types and their messages can embed signed addresses
                raise LinkSaveError("RESOLVE_FAILED") from None
            if cookies is not None:
                # Written before the download, so a later run that reuses these bytes knows a login fetched them,
                # whatever happened to record.json. The marker goes with the cache folder.
                (directory / _LOGIN_MARKER).touch()
            downloaded, language = await asyncio.to_thread(_download, raw, directory, cap, cookies)
            media = Path(downloaded["requested_downloads"][0]["filepath"])
            subtitle = (
                (downloaded.get("requested_subtitles") or {})
                .get(language or "", {})
                .get("filepath")
            )
            send_path, send_name, mime = _settle_container(
                media, directory, f"{provider_id or 'link'}"
            )
            size = send_path.stat().st_size
            if size > cap:
                raise LinkSaveError("TOO_LARGE")
            sha256 = _digest(send_path)
            meta = {
                "title": downloaded.get("title"),
                "source_kind": link_providers.source_kind(key),
                # Any run that fetched these cached bytes with a login protects the Source that keeps them.
                "used_login": (directory / _LOGIN_MARKER).exists(),
                "record": link_resolver.link_record(
                    raw, key, provider_id or str(raw.get("id")), canonical, notes
                ),
                "sha256": sha256,
                "size": size,
                "name": send_name,
                "mime": mime,
            }
            text, why = _transcript(Path(subtitle) if subtitle else None)
            meta["transcript"], meta["transcript_note"] = text, why
            private_json.write_object(directory / "record.json", meta)
            handle = await _upload(client, directory, send_path, meta, upload_transport)
        meta = private_json.read_object(directory / "record.json") or {}
        return await _save_held(
            client, directory, canonical, handle, meta, note, cookies is not None, notes
        )
    finally:
        os.umask(previous_umask)


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


async def _attach(
    descriptor: dict[str, Any], directory: Path, path: Path, root: Path, name: str, upload_transport, *, quiet: bool = False
) -> dict[str, Any] | None:
    """Spend one upload ticket on `path`, read under `root`. Returns the held handle, or None when the transfer did not finish."""
    from . import __main__ as cli

    descriptor_file = directory / "handoff.json"
    private_json.write_object(descriptor_file, descriptor)
    arguments = types.SimpleNamespace(
        handoff_file=str(descriptor_file), file=path.name, root=str(root), filename=name, lane=None
    )
    received: list[dict[str, Any]] = []
    with contextlib.ExitStack() as hush:
        if quiet:
            hush.enter_context(contextlib.redirect_stderr(io.StringIO()))
        code = await asyncio.to_thread(
            cli._attach_handoff, arguments, transport=upload_transport, on_receipt=received.append
        )
    descriptor_file.unlink(missing_ok=True)
    return received[0] if code == 0 and received else None


async def _upload(
    client, directory: Path, path: Path, meta: dict[str, Any], upload_transport, root: Path | None = None
) -> dict[str, Any]:
    """Send the file through a held ticket and return the held handle. A saved ticket is tried first so an interrupted upload resumes.

    `root` is the folder the file is read from; it defaults to the cache folder, where a download lives.
    """
    ticket_path = directory / "ticket.json"
    saved = private_json.read_object(ticket_path)
    fresh_enough = (
        saved is not None
        and saved.get("sha256") == meta["sha256"]
        and time.time() - saved.get("issued", 0) < _TICKET_MAX_AGE_SECONDS
    )
    for attempt in ((saved["descriptor"],) if fresh_enough else ()) + (None,):
        if attempt is None:
            descriptor = await _call(
                client,
                "upload_files",
                {
                    "hold": True,
                    "lane": "source",
                    "expected_sha256": meta["sha256"],
                    "size_bytes": meta["size"],
                    # A file under the one-shot limit takes no resumable session, and its ticket needs the name.
                    "filename": meta["name"],
                },
                "the upload of the file",
            )
            private_json.write_object(
                ticket_path,
                {"descriptor": descriptor, "sha256": meta["sha256"], "issued": time.time()},
            )
        else:
            descriptor = attempt
        # A saved ticket may be spent; its refusal is not shown, the fresh ticket's is.
        held = await _attach(
            descriptor, directory, path, root or directory, meta["name"], upload_transport,
            quiet=attempt is not None,
        )
        if held is not None:
            if attempt is not None and not _still_held(held):
                # The saved ticket replayed the receipt of a hold that has since expired: send on a fresh ticket.
                # A fresh receipt is trusted as issued, so a skewed device clock cannot refuse it.
                ticket_path.unlink(missing_ok=True)
                continue
            private_json.write_object(directory / "handle.json", held)
            return held
        # A failed transfer keeps the saved ticket, so the next run resumes from the acknowledged offset.
    raise LinkSaveError("UPLOAD_FAILED")


def _still_held(handle: dict[str, Any]) -> bool:
    """Whether the service still holds a saved handle, by the expiry its receipt names, with time left to redeem it."""
    try:
        expires = dt.datetime.fromisoformat(
            str(handle["expires_at"]).replace("Z", "+00:00")
        ).timestamp()
    except (KeyError, ValueError):
        return False
    return time.time() < expires - _HOLD_MARGIN_SECONDS


def _argument_bytes(arguments: dict[str, Any]) -> int:
    """The size of a call's arguments as the client writes them into its request."""
    return len(json.dumps(arguments, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"))


async def _save_confirmed(
    client, directory: Path, arguments: dict[str, Any], sha256: str
) -> dict[str, Any]:
    """Call `save_source` and return the receipt of its one file, once the service confirms the bytes it stored."""
    try:
        saved = await _call(client, "save_source", arguments, "the save")
    except LinkSaveError:
        # The next run asks the saved ticket again: a live hold is replayed, an expired one is sent afresh.
        (directory / "handle.json").unlink(missing_ok=True)
        raise
    stored = (saved.get("files") or [{}])[0]
    if stored.get("outcome") not in ("stored", "replayed") or stored.get("hash") != sha256:
        (directory / "handle.json").unlink(missing_ok=True)
        raise _unconfirmed("the stored file", stored)
    return stored


async def _save_held(
    client,
    directory: Path,
    canonical: str,
    handle: dict[str, Any],
    meta: dict[str, Any],
    note: str,
    login: bool,
    notes: list[str],
) -> Outcome:
    file = handle["file"]
    record = dict(meta["record"])
    # A login used by this run or by the run that downloaded the file protects the Source and its original.
    protect = login or bool(meta.get("used_login")) or (directory / _LOGIN_MARKER).exists()
    options: dict[str, Any] = {"link": record}
    if protect:
        options["raw_protection"] = True
    arguments: dict[str, Any] = {
        "title": meta.get("title")
        or record.get("title")
        or f"{record['provider']} {record['provider_id']}",
        "source_kind": meta["source_kind"],
        "files": [file],
        "detail": "full",
        "options": options,
    }
    if note.strip():
        # The person's own words get their own section, apart from the post's description.
        arguments["why"] = note.strip()
    captions, left_out, stored = meta.get("transcript"), meta.get("transcript_note"), None
    if captions:
        with_captions = {
            **arguments,
            "options": {**options, "transcriptions": [{"file_id": file["file_id"], "text": captions}]},
        }
        if _argument_bytes(with_captions) <= _MAX_ARGUMENT_BYTES:
            try:
                stored = await _save_confirmed(client, directory, with_captions, meta["sha256"])
            except _Refused as refusal:
                # The save below repeats a refusal that is about something else, and the person then reads that one.
                if refusal.service_code not in _TEXT_REFUSED:
                    raise
        if stored is None:
            left_out = (
                f"the service does not take {len(captions):,} characters of captions with a file, so the recording was "
                "saved without them, and the service transcribes it"
            )
            captions = None
    if stored is None:
        stored = await _save_confirmed(client, directory, arguments, meta["sha256"])
    _discard_cache(canonical)
    if stored.get("state") == "already_stored":
        # The service kept the earlier copy and wrote nothing new: this address, note and record went nowhere.
        return Outcome(
            f"Already saved: the same media is kept as {stored.get('page')}; "
            "this address, your note and its link record were not added.",
            [f"source: {stored.get('page')}", *notes],
        )
    transcript = (
        "its transcript"
        if captions
        else "a transcript that follows when transcription finishes"
    )
    diagnostics = [
        f"source: {stored.get('page')}",
        f"size: {meta['size']:,} bytes",
        f"raw protected: {'yes' if protect else 'no'}",
    ]
    if left_out:
        diagnostics.append(f"captions: {left_out}")
    return Outcome(
        f"Saved: {record.get('title') or record['provider_id']} is kept with its original, its link and {transcript}.",
        [*diagnostics, *notes],
    )


# --- A file the person holds ------------------------------------------------------------------------------

#: The metadata file is read whole, so it has a bound; a post with many comments is far below it.
_MAX_INFO_BYTES = 256 * 1024**2
#: yt-dlp documents `availability` as one of private, premium_only, subscriber_only, needs_auth, unlisted or public.
#: Only this one value releases raw protection: the person's downloader may have used a login that the file does not report.
_PUBLIC = "public"


@dataclass(frozen=True, slots=True)
class _FileTie:
    """What the metadata and the link agree on: the provider, the id the record needs, and the Source's address."""

    key: str | None
    #: None when no id ties the file to the link; the Source then keeps no link record.
    provider_id: str | None
    address: str
    #: The metadata states nothing that names the link's item, so none of it is used.
    untied: bool = False
    #: The record's id and address come from the link alone, so a value the record refuses is the link's.
    from_link: bool = True


@dataclass(frozen=True, slots=True)
class _FiledDiscussion:
    page: str
    kept: int
    held: int
    stated: int | None
    bounded: bool = False


def _local_media(text: str) -> Path:
    """The person's media file at its real path, or FILE_UNREADABLE. The service never reads this path: its bytes go up."""
    path = Path(os.path.realpath(os.path.expanduser(text)))
    try:
        if not path.is_file():
            raise OSError
        with path.open("rb"):
            pass
    except OSError:
        raise LinkSaveError("FILE_UNREADABLE") from None
    name = path.name
    # The upload ticket names the file, and refuses a name that is not one plain line.
    if held_uploads.upload_filename(name) != name or name.splitlines() != [name] or "\0" in name:
        raise LinkSaveError("FILE_UNREADABLE", "the file name is not one plain line; rename the file and run the command again")
    return path


def _read_info(text: str) -> dict[str, Any]:
    """The metadata file as a JSON object, or INFO_UNREADABLE."""
    try:
        with open(os.path.expanduser(text), "rb") as stream:
            data = stream.read(_MAX_INFO_BYTES + 1)
        if len(data) > _MAX_INFO_BYTES:
            raise ValueError
        parsed = json.loads(data)
    except (OSError, ValueError, RecursionError):
        raise LinkSaveError("INFO_UNREADABLE") from None
    if not isinstance(parsed, dict):
        raise LinkSaveError("INFO_UNREADABLE")
    return parsed


def _plain_item_address(link: str) -> str | None:
    """The address of the one item that `link` shows inside a playlist or collection, else None. Reads no network.

    The resolver's own semantics decide: the link without one of its query parameters is an address that an extractor
    declares a single item (`is_single_video`), so the id in the link itself is the collection's.
    """
    parts = urlsplit(link)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    for skipped in range(len(pairs)):
        plain = urlunsplit(parts._replace(query=urlencode(pairs[:skipped] + pairs[skipped + 1 :])))
        extractor = find_extractor(plain)
        if extractor is not None and extractor.is_single_video(plain):
            return plain
    return None


def _stated_ids(info: dict[str, Any]) -> set[str]:
    """The item ids that the metadata states: its `id`, and its `display_id`, which some providers keep for the post."""
    return {
        str(value)
        for value in (info.get("id"), info.get("display_id"))
        if isinstance(value, str | int) and not isinstance(value, bool) and str(value).strip()
    }


def _tie_to_link(link: str, info: dict[str, Any] | None) -> _FileTie:
    """Check that the metadata describes the link's item, and settle the provider, the id and the address. Reads no network."""
    extractor = find_extractor(link)
    key = extractor.ie_key() if extractor else None
    link_id = extractor.get_temp_id(link) if extractor else None
    if extractor is not None and not (single := extractor.is_single_video(link)):
        # A link that may name a collection carries the collection's id, which must never be recorded as the item's.
        plain = _plain_item_address(link)
        if plain is not None:
            raise LinkSaveError(
                "PLAYLIST_REFUSED",
                "the link names one item inside a playlist or collection, so its id is the collection's; "
                f"run the command again with {plain} as the link",
            )
        if single is False:  # None is unknown: many providers' posts may hold several items, and their id is the post's
            raise LinkSaveError("PLAYLIST_REFUSED")
    if info is None:
        return _FileTie(key, link_id, link_providers.canonical_url(key, link_id) or link)
    if extractor is None:
        raise LinkSaveError(
            "LINK_FILE_MISMATCH",
            "no provider matches the link, so the metadata file cannot be checked against it; "
            "give the post's own link, or leave out --info",
        )
    stated_page = info.get("webpage_url")
    page = duplicates.canonical_url(stated_page) if isinstance(stated_page, str) else None
    if link_id is None:
        # No id in the link's match: only the page address can tie the file to the link.
        if page is None or page != duplicates.canonical_url(link):
            return _FileTie(key, None, link, untied=True)
        stated_id = info.get("id")
        usable = isinstance(stated_id, str | int) and not isinstance(stated_id, bool) and str(stated_id).strip()
        return _FileTie(key, str(stated_id) if usable else None, page, from_link=False)
    address = link_providers.canonical_url(key, link_id)
    page_id = extractor.get_temp_id(page) if page is not None and extractor.suitable(page) else None
    if page_id == link_id:
        # The page ties first, and the file's `id` and `extractor_key` are not compared: many providers state the
        # media's own id there, not the post's, and a post that embeds another site's player states that player's.
        return _FileTie(key, link_id, address or page, from_link=address is not None)
    if page_id is not None:
        raise LinkSaveError("LINK_FILE_MISMATCH")  # the page names another item of the link's provider
    stated = _stated_ids(info)
    if not stated:
        # No page of the link's provider and no id: any other JSON object ties to nothing, and its `availability`
        # must not release raw protection.
        return _FileTie(key, link_id, address or link, untied=True)
    # An id ties only with the link's provider: another provider's item may carry the same id.
    if link_id in stated and info.get("extractor_key") in (None, key):
        return _FileTie(key, link_id, address or link)
    raise LinkSaveError("LINK_FILE_MISMATCH")


def _file_name(path: Path) -> str:
    """The upload name: the person's own name, except that a transport stream keeps its true suffix."""
    return f"{path.stem}.ts" if _is_transport_stream(path) else path.name


def _discussion_name(tie: _FileTie) -> str:
    stem = "-".join(
        "".join(c if c.isalnum() or c in "-_" else "-" for c in part)[:80] for part in (tie.key, tie.provider_id) if part
    )
    return f"{stem or 'post'}-discussion.json"


class _DiscussionTooLarge(Exception):
    """The service keeps no file as large as the reduced comments. A rerun cannot change that, so the save goes on without them."""


async def _file_discussion(
    client, directory: Path, info: dict[str, Any], tie: _FileTie, settings: dict[str, Any],
    scope: str, category: str, protect: bool, upload_transport,
) -> _FiledDiscussion | None:
    """File the reduced comments as an Evidence page, once. A rerun after an interruption reuses the page its cache names.

    Raises `_DiscussionTooLarge` for comments larger than the service keeps; the caller files the media without them.
    """
    cached = private_json.read_object(directory / "discussion-page.json")
    if cached is not None:
        return _FiledDiscussion(**cached)
    reduced = link_discussion.reduce(
        info, provider=tie.key, provider_id=tie.provider_id, page_url=tie.address,
        max_comments=settings["max_comments"], now=dt.datetime.now(dt.UTC),
        # The bound that dataset.query reads: a larger file would be kept but refused when read.
        max_bytes=query_data.MAX_FILE_BYTES,
    )
    if not reduced.held:
        return None
    path = directory / "discussion.json"
    if path.is_file():  # a rerun sends the bytes of the first reduction
        # The counts the line reports are the sent file's own, not a fresh reduction's under newer settings.
        try:
            sent = json.loads(path.read_bytes())
            reduced = link_discussion.Discussion(
                document=sent, kept=sent["comments_kept"], held=sent["comments_in_metadata"],
                stated=None if sent["comment_count"] == link_discussion.UNKNOWN else sent["comment_count"],
                bounded=bool(sent.get("stopped_by_size")),
            )
        except (ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)  # a damaged cache file is rebuilt from this run's reduction
    if not path.is_file():
        # The service sends a file larger than one request in parts, so only its own refusal below bounds the size.
        path.write_bytes(reduced.to_bytes())
    name = _discussion_name(tie)
    digest = await asyncio.to_thread(_digest, path)
    # The file is read under the cache folder; a file larger than one request gets a ticket that sends it in parts.
    size = path.stat().st_size
    try:
        descriptor = await _call(
            client, "upload_files",
            {"hold": True, "lane": "evidence", "expected_sha256": digest, "size_bytes": size, "filename": name},
            "the upload of the comments",
        )
    except _Refused as refused:
        if refused.service_code != "TOO_LARGE":
            raise
        # The file is over the largest one the service keeps, so a rerun with the same limits cannot change that and
        # the save goes on without the comments. Nothing is cached: a rerun after a limit changes reduces them afresh.
        path.unlink(missing_ok=True)
        raise _DiscussionTooLarge(f"the service refused their file. {refused.reason}") from None
    held = await _attach(descriptor, directory, path, directory, name, upload_transport)
    if held is None:
        raise LinkSaveError("UPLOAD_FAILED")
    saved = await _call(
        client, "save_evidence",
        {
            "scope": scope, "category": category, "files": [held["file"]], "detail": "full",
            "description": f"The reduced comments of {tie.address}",
            **({"options": {"raw_protection": True}} if protect else {}),
        },
        "the save of the comments",
    )
    stored = (saved.get("files") or [{}])[0]
    page = stored.get("page") or (stored.get("caption") or {}).get("page")
    if stored.get("state") not in ("stored", "already_stored") or not page:
        raise _unconfirmed("the discussion page", stored)
    filed = _FiledDiscussion(page, reduced.kept, reduced.held, reduced.stated, reduced.bounded)
    private_json.write_object(directory / "discussion-page.json", asdict(filed))
    return filed


def _unexpected_arguments(message: str) -> set[str]:
    """The arguments that an operation refusal says it did not expect, from its "unexpected for <action>: a, b" clause.

    The refusal carries no structured list, only this text, which `cli_ops.argument_misfit_text` writes in clauses
    split by "; ". Every by_url refusal of a current service also names `sha256` in its "allowed:" clause, so only
    the unexpected clause may decide that the service predates the argument.
    """
    for clause in message.split(";"):
        head, _, names = clause.partition(":")
        if head.strip().lower().startswith("unexpected for "):
            return {name.strip().rstrip(".") for name in names.split(",")}
    return set()


async def _pre_check(client, address: str, sha256: str | None, notes: list[str]) -> dict[str, Any]:
    """`sources.by_url` for the address, and for the bytes when `sha256` is given.

    A service that predates the `sha256` argument refuses the whole call. The refusal comes back as a reply body
    (not a protocol error) that names the argument, so the command asks again without it and says what that loses.
    Any other refusal stops the command: a reply with no answer in it must not read as "not saved yet".
    """
    arguments: dict[str, Any] = {"url": address, **({"sha256": sha256} if sha256 else {})}
    try:
        return await _call(
            client, "inspect_memory", {"operation": "sources.by_url", "arguments": arguments}, "the pre-check"
        )
    except _Refused as refused:
        if (
            not sha256
            or refused.service_code != "INVALID_OPERATION_ARGUMENTS"
            or "sha256" not in _unexpected_arguments(refused.reason)
        ):
            raise
        notes.append(
            "the service is older than this command, so it could not check whether these bytes are already kept under "
            "another address; upgrade Evermatter where the service runs to get that check"
        )
    return await _pre_check(client, address, None, notes)


async def run_file(
    link: str,
    *,
    media: str,
    info: str | None = None,
    kind: str | None = None,
    discussion_scope: str | None = None,
    discussion_category: str | None = None,
    note: str = "",
    service: str | None = None,
    client_factory: Callable[[str], Client] | None = None,
    upload_transport=None,
) -> Outcome:
    """File a media file the person holds as the Source of `link`. No request reaches the link's site and nothing is downloaded."""
    link = _valid_link(link)
    for flag, value in (("--discussion-scope", discussion_scope), ("--discussion-category", discussion_category)):
        refusal = None if value is None else preserve.destination_segment_refusal(value, field=flag)
        if refusal:
            raise LinkSaveError("OPTION_INVALID", refusal)
    path = _local_media(media)
    metadata = _read_info(info) if info else None
    tie = _tie_to_link(link, metadata)
    if tie.untied:
        # Nothing ties this file to the link, so none of it is used: not its title, comments or availability.
        metadata = None
    kind = (kind or "").strip() or link_providers.matched_source_kind(tie.key)
    if not kind:
        raise LinkSaveError("KIND_REQUIRED")
    # Raw protection is released only for a public item: a wrong protect costs an owner-only copy, a wrong release shows paid content.
    protect = (metadata or {}).get("availability") != _PUBLIC
    notes: list[str] = []
    # Built before the first request: a value the record refuses must stop the command before anything is filed.
    record = _file_link_record(metadata, tie, notes)
    digest = await asyncio.to_thread(_digest, path)
    size = path.stat().st_size
    name = _file_name(path)
    try:
        mcp_url = client_config.normalize_mcp_url(service or cli_sign_in.registered_service_url())
    except ValueError as error:
        raise LinkSaveError("SERVICE_UNREACHABLE", f"--service is not a usable address: {error}") from None
    factory = client_factory or (lambda url: Client(url, auth=cli_sign_in.oauth(url), timeout=120))
    # One cache folder per address and file, apart from the folders of the download path.
    fingerprint = f"{tie.address}\0{digest}"
    async with factory(mcp_url) as client:
        # The bytes are matched only for a capture that is not protected; the service never answers for a protected one.
        found = await _pre_check(client, tie.address, None if protect else digest, notes)
        if found.get("state") == "unknown":
            notes.append("the service could not say whether this link is saved; the save continues")
        sources = (found.get("sources") or []) if found.get("state") == "found" else []
        # A service without `keeps_original` may still send `holds_content`: a Source that holds no content keeps no
        # original, so it lets the file in. A service that sends neither stops the save on any match, as a download.
        kept = next((s for s in sources if s.get("keeps_original", s.get("holds_content", True))), None)
        if kept is not None:
            _discard_cache(fingerprint)
            return Outcome(
                f"Already saved: {kept.get('title') or tie.address} is a Source here; nothing was uploaded and no discussion was filed.",
                [f"source: {kept.get('path')}", f"address: {found.get('url')}"],
            )
        same = found.get("same_bytes") or {}
        if same.get("state") == "found":
            _discard_cache(fingerprint)
            return Outcome(
                f"Already saved: the same media is kept as {same.get('path')}; nothing was uploaded and no discussion was filed.",
                [f"source: {same.get('path')}", f"address: {found.get('url')}"],
            )
        if same.get("state") == "unknown":
            notes.append("the service could not say whether these bytes are kept; the save continues")
        cap = int(found.get("max_upload_bytes") or upload_sessions.max_bytes_from_env())
        if size > cap:
            raise LinkSaveError("TOO_LARGE")
        settings = found.get("discussion")
        # A reply without the settings is an older service, which keeps no discussion.
        known = isinstance(settings, dict) and all(
            isinstance(settings.get(field), expected)
            for field, expected in (("max_comments", int), ("scope", str), ("category", str))
        )
        return await _save_local_file(
            client, path, name, digest, size, metadata, tie, record, kind, protect, note, fingerprint,
            settings if known else None, discussion_scope, discussion_category, bool(sources), notes, upload_transport,
        )


def _file_link_record(metadata: dict[str, Any] | None, tie: _FileTie, notes: list[str]) -> dict[str, str] | None:
    """The link record of a held file, or None when the link names no item; LINK_RECORD_INVALID when a value is refused."""
    if tie.provider_id is None or tie.key is None:
        return None
    try:
        return link_resolver.link_record(metadata or {}, tie.key, tie.provider_id, tie.address, notes)
    except ValueError as error:
        detail = str(error).removeprefix("INVALID_LINK_RECORD: ")
        # The metadata's other values are cleaned to what the record takes, so only the id or the address can be
        # refused; when both come from the link, the link is the value to change.
        if tie.from_link:
            raise LinkSaveError(
                "LINK_RECORD_INVALID",
                f"the link holds a value that the link record refuses; give the post's own shorter address as the link ({detail})",
            ) from None
        raise LinkSaveError("LINK_RECORD_INVALID", f"{_FIXES['LINK_RECORD_INVALID']} ({detail})") from None


async def _save_local_file(
    client, path: Path, name: str, digest: str, size: int, metadata: dict[str, Any] | None, tie: _FileTie,
    record: dict[str, str] | None, kind: str, protect: bool, note: str, fingerprint: str, settings: dict[str, Any] | None,
    scope: str | None, category: str | None, earlier_note: bool, notes: list[str], upload_transport,
) -> Outcome:
    directory = _cache_directory(fingerprint)
    previous_umask = os.umask(0o077)  # every file this run writes is 0600
    try:
        filed = None
        # The discussion goes first: a session may hold no more bytes than its largest single hold, so the small
        # file of comments cannot be held beside a large media file.
        not_kept = None
        if metadata is not None and settings is not None:
            try:
                filed = await _file_discussion(
                    client, directory, metadata, tie, settings,
                    scope or settings["scope"], category or settings["category"], protect, upload_transport,
                )
            except _DiscussionTooLarge as too_large:
                not_kept = str(too_large)
        elif metadata is not None and metadata.get("comments"):
            notes.append("the service does not keep a discussion, so the comments were not filed")
        handle = private_json.read_object(directory / "handle.json")
        if handle is None or not _still_held(handle):
            handle = await _upload(
                client, directory, path, {"sha256": digest, "size": size, "name": name}, upload_transport, root=path.parent
            )
        options: dict[str, Any] = {}
        if record is not None:
            options["link"] = record
        if filed is not None:
            options["discussion"] = filed.page
        if protect:
            options["raw_protection"] = True
        arguments: dict[str, Any] = {
            "title": link_resolver.line((metadata or {}).get("title")) or link_resolver.line(path.stem) or _title_for(tie.address),
            "source_kind": kind,
            "files": [handle["file"]],
            "detail": "full",
            **({"options": options} if options else {}),
            # A record carries the address; with none, the Source is filed under the link as given.
            **({} if record is not None else {"url": tie.address}),
        }
        if note.strip():
            arguments["why"] = note.strip()
        stored = await _save_confirmed(client, directory, arguments, digest)
        _discard_cache(fingerprint)
        source = stored.get("page")
        lead = f"{name} is kept"
        if stored.get("state") == "already_stored":
            where = f"the same media is kept as {source}; this address, your note and its link record were not added"
            if filed is not None:
                where += f", and the discussion page {filed.page} has no Source that points to it"
            return Outcome(f"Already saved: {where}.", [f"source: {source}", *notes])
        parts = [f"{lead} with its link"]
        if filed is not None:
            parts[0] += f" and {filed.kept} of {filed.held} comments" if filed.kept < filed.held else f" and {filed.kept} comments"
            # The site's count can include removed or held comments, so the line states it and claims no cause.
            if filed.stated is None:
                parts[0] += " (the site's total is unknown)"
            elif filed.stated != filed.held:
                parts[0] += f" (the site states {filed.stated})"
            if filed.bounded:
                parts[0] += "; the rest would make the file too large to read back"
        first = f"Saved: {parts[0]}; nothing was downloaded."
        if earlier_note:
            first += " The earlier note on this link stays."
        if not_kept is not None:
            first += f" The comments were not kept: {not_kept}."
        if filed is None and not_kept is None and metadata is not None and settings is not None:
            stated = link_discussion.stated_count(metadata)
            if stated:
                # The downloader writes the count but no comments unless asked, so name the option that fetches them.
                # The Source is now saved, and a rerun cannot add comments to it, so the advice is for the next post.
                first += (f" The metadata holds none of the {stated} comments the site states, so this post is saved"
                          " without them and saving it again will not add them. To keep a post's comments, have the"
                          " downloader write them (yt-dlp --write-comments) before you save it.")
        if tie.untied:
            first += " The metadata was not tied to the link, so none of it was used."
        diagnostics = [f"source: {source}", f"size: {size:,} bytes", f"raw protected: {'yes' if protect else 'no'}"]
        if filed is not None:
            diagnostics += [
                f"discussion: {filed.page}",
                f"comments: {filed.kept} kept of {filed.held} in the metadata; the site states "
                + (str(filed.stated) if filed.stated is not None else "no count"),
                "the comments are read from the discussion page's dataset card with inspect_memory(operation='dataset.query', "
                "arguments={'path': <the card's file>, 'record_path': 'comments'}); recall does not search them",
            ]
        return Outcome(first, [*diagnostics, *notes])
    finally:
        os.umask(previous_umask)

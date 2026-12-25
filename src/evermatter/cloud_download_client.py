"""Download preserved originals from Evermatter Cloud over the owner's OAuth: verified bytes, or no file."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import string
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlsplit

import httpx2
from fastmcp.client.auth.oauth import ClientNotFoundError, OAuth
from mcp.client.auth.exceptions import OAuthFlowError

from . import wire_headers
from .cloud_import_client import (
    CloudImportClientConfig,
    add_endpoint_arguments,
    authorized_api_client,
    cloud_oauth,
    safe_code,
    server_code,
)

CHUNK_BYTES = 1 << 20
# A refusal is a short JSON object; anything longer is not read.
REFUSAL_BYTES = 64 * 1024
_DISPOSITION_PREFIX = "attachment; filename*=utf-8''"
# The route of the signed-in download link that a Cloud reply carries.
_LINK_ROUTE = "/api/evermatter/cloud/download"
# What a sign-in that did not finish raises. The library's browser steps raise broad types, a timeout or a plain
# RuntimeError, so `_OneSignIn` names them where they run: a broken transfer raises a RuntimeError too.
_SIGN_IN_FAILURES = (OAuthFlowError, ClientNotFoundError)
_SIGN_IN_UNFINISHED = "the sign-in did not finish, so this file was not fetched"
_SIGN_IN_REFUSED = "the Cloud service did not accept the sign-in, so this file was not fetched"


class _OneSignIn(OAuth):
    """The sign-in of `cloud download`: one run asks the person once, and a failed browser step says so.

    The library starts another browser sign-in on its own when a later request gets a 401, or when the one before
    it broke off; here that is a failed sign-in instead.
    """

    _asked = False

    async def redirect_handler(self, authorization_url: str) -> None:
        if self._asked:
            raise OAuthFlowError("this run already asked for a sign-in")
        try:
            await super().redirect_handler(authorization_url)
        except ClientNotFoundError:
            raise  # the library's own handling of a stale registration reads this one
        except Exception as error:
            raise OAuthFlowError("the browser sign-in could not be opened") from error
        self._asked = True

    async def callback_handler(self):
        try:
            return await super().callback_handler()
        except Exception as error:  # a timeout or a refusal, which the library raises inside a group
            raise OAuthFlowError("the browser sign-in did not finish") from error


def _signed_in_client(config: CloudImportClientConfig) -> httpx2.AsyncClient:
    return authorized_api_client(config, cloud_oauth(config, _OneSignIn))


class CloudDownloadError(Exception):
    """A refusal whose code and message are safe to print."""

    def __init__(self, code: str, message: str):
        super().__init__(code)
        self.code = code
        self.message = message


def _link_path(value: str) -> str:
    """The vault path that a reply's download link carries as its `path`.

    Nothing else is read from the link. Its host is never used: the request, and with it the OAuth bearer, goes
    to the configured gateway.
    """
    refused = CloudDownloadError("LINK_NOT_ACCEPTED", "pass each download link exactly as the reply gives it")
    try:
        link = urlsplit(value)
        query = parse_qsl(link.query, keep_blank_values=True, errors="strict")
    except ValueError:
        raise refused from None
    if (link.scheme != "https" or not link.netloc or link.path != _LINK_ROUTE or link.fragment
            or len(query) != 1 or query[0][0] != "path" or not query[0][1]):
        raise refused
    return query[0][1]


def _failure(error: Exception) -> dict:
    """What a result says of a failure: a stable code and message, and never a transport's own message."""
    if isinstance(error, CloudDownloadError):
        return {"error": error.code, "message": error.message}
    return {"error": type(error).__name__}


def _refusal(response: httpx2.Response, body: bytes) -> CloudDownloadError:
    """The cell's stable code when its JSON body names one, else the gateway's or the status."""
    try:
        code = safe_code(json.loads(body)["code"])
    except (ValueError, KeyError, TypeError):
        code = None
    code = code or server_code(httpx2.Response(response.status_code, content=body))
    return CloudDownloadError(code, "the Cloud service refused the download")


async def _read_refusal(response: httpx2.Response) -> bytes:
    body = b""
    async for chunk in response.aiter_bytes(CHUNK_BYTES):
        body += chunk
        if len(body) >= REFUSAL_BYTES:
            return body[:REFUSAL_BYTES]
    return body


def _holds(path: Path, sha256: str) -> bool:
    """Whether `path` is a regular file of exactly the bytes with this digest."""
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as stored:
        return hashlib.file_digest(stored, "sha256").hexdigest() == sha256


def _place(pending: Path, final: Path, *, overwrite: bool, advice: str) -> None:
    """Move the verified file into place; without `overwrite` an existing target is kept."""
    if overwrite:
        os.replace(pending, final)
        return
    try:
        if os.name == "nt":
            os.rename(pending, final)  # fails on an existing target
        else:
            os.link(pending, final)  # fails on an existing target; the pending name is removed by the caller
    except FileExistsError:
        raise CloudDownloadError("FILE_EXISTS", f"{final} already exists{advice}") from None


def _digest(value: str | None) -> str:
    value = (value or "").lower()
    # A format check on a digest header: without a verifiable digest the file is never kept.
    if len(value) != 64 or not all(char in string.hexdigits for char in value):
        raise CloudDownloadError("DIGEST_UNAVAILABLE", "the response carries no digest to verify against")
    return value


def _count(value: str | None, code: str) -> int:
    if value is None or not value.isascii() or not value.isdigit():
        raise CloudDownloadError(code, "the response does not state a byte count to verify against")
    return int(value)


def _plain_name(name: str) -> bool:
    # nosemgrep: ep-word-membership -- the two directory entries no file can be named.
    return bool(name) and name not in (".", "..") and Path(name).name == name and all(ord(char) >= 32 for char in name)


def _file_name(disposition: str, path: str) -> str:
    """The server's file name when it is a plain name, else the last segment of the requested path."""
    name = unquote(disposition[len(_DISPOSITION_PREFIX):]) if disposition.startswith(_DISPOSITION_PREFIX) else ""
    if not _plain_name(name):
        name = Path(path).name
    if not _plain_name(name):
        raise CloudDownloadError("FILE_NAME_UNAVAILABLE", "the response names no usable file name")
    return name


async def download_original(
    config: CloudImportClientConfig, path: str, out_dir: Path, *, api=None, overwrite: bool = False,
    by_digest: bool = False,
) -> dict:
    """Stream the original to a private file in `out_dir`; keep it only if size and SHA-256 verify.

    With `by_digest` the file goes into a folder of `out_dir` named by the first 12 characters of its SHA-256, so
    two originals of one name do not meet, and the same bytes that already stand there count as kept.
    """
    gateway = urlsplit(config.mcp_url)
    if gateway.scheme != "https" or not gateway.hostname or gateway.username or gateway.password:
        raise CloudDownloadError("URL_NOT_HTTPS", "the Cloud URL is not a plain https URL")
    url = f"https://{gateway.netloc}/download?path={quote(path, safe='')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    descriptor, pending_name = tempfile.mkstemp(prefix=".exomem-download-", suffix=".part", dir=out_dir)
    pending = Path(pending_name)
    own_api = api is None
    if api is None:
        api = _signed_in_client(config)
    try:
        digest, written = hashlib.sha256(), 0
        with os.fdopen(descriptor, "wb") as output:
            # No redirects: the OAuth bearer must not follow a redirect to a host the gateway did not name.
            async with api.stream("GET", url, headers={"accept-encoding": "identity"},
                                  follow_redirects=False, timeout=httpx2.Timeout(30, read=120)) as response:
                if response.is_redirect:
                    raise CloudDownloadError("DOWNLOAD_REDIRECTED", "the Cloud service redirected; refusing to follow it")
                if response.status_code == 401:
                    raise CloudDownloadError("SIGN_IN_FAILED", _SIGN_IN_REFUSED)
                if response.status_code != 200:
                    raise _refusal(response, await _read_refusal(response))
                # Each accepts the `x-evermatter-` spelling too; writers flip in a later release.
                sha256 = _digest(wire_headers.read(response.headers.get, "x-exomem-sha256"))
                size = _count(wire_headers.read(response.headers.get, "x-exomem-size"), "SIZE_UNAVAILABLE")
                if _count(response.headers.get("content-length"), "SIZE_UNAVAILABLE") != size:
                    raise CloudDownloadError("SIZE_MISMATCH", "the download length differs from the original's recorded size")
                name = _file_name(response.headers.get("content-disposition", ""), path)
                final = (out_dir / sha256[:12] if by_digest else out_dir) / name
                if by_digest and _holds(final, sha256):
                    return {"path": str(final), "bytes": size, "sha256": sha256}
                # Raw bytes, so the digest covers exactly what the service sent.
                async for chunk in response.aiter_raw(CHUNK_BYTES):
                    written += len(chunk)
                    if written > size:
                        raise CloudDownloadError("SIZE_MISMATCH", "the download is larger than the original's recorded size")
                    digest.update(chunk)
                    output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if written != size:
            raise CloudDownloadError("SIZE_MISMATCH", "the download is smaller than the original's recorded size")
        if digest.hexdigest() != sha256:
            raise CloudDownloadError("DIGEST_MISMATCH", "the download does not match the original's recorded digest")
        final.parent.mkdir(exist_ok=True)
        advice = ", and it holds other bytes; it was left as it is" if by_digest else "; use --overwrite to replace it"
        try:
            _place(pending, final, overwrite=overwrite, advice=advice)
        except CloudDownloadError:
            # Another run may have put the same bytes there since the check above.
            if not (by_digest and _holds(final, sha256)):
                raise
    except _SIGN_IN_FAILURES:
        # Every caller, speaker enrolment included, reports this error and no other.
        raise CloudDownloadError("SIGN_IN_FAILED", _SIGN_IN_UNFINISHED) from None
    except httpx2.RequestError as error:
        # The client signs in around the download request, so one that failed to another address was the sign-in's.
        if error.request.url != httpx2.URL(url):
            raise CloudDownloadError("SIGN_IN_FAILED", _SIGN_IN_UNFINISHED) from None
        raise
    finally:
        pending.unlink(missing_ok=True)
        if own_api:
            await api.aclose()
    return {"path": str(final), "bytes": written, "sha256": sha256}


async def _download_links(config: CloudImportClientConfig, links: list[str], out_dir: Path, *, api=None) -> bool:
    """Fetch each link under one sign-in and print one result for it; whether every file was kept.

    A file that fails does not stop the next one. A sign-in that fails or is refused does, because each further
    file would ask the person to sign in again.
    """
    own_api = api is None
    if api is None:
        api = _signed_in_client(config)
    kept_all, sign_in_failure = True, None
    try:
        for number, link in enumerate(links, 1):
            try:
                path = _link_path(link)
                if sign_in_failure:
                    result = {"ok": False, "file": number, **sign_in_failure}
                else:
                    kept = await download_original(config, path, out_dir, api=api, by_digest=True)
                    result = {"ok": True, "file": number, **kept}
            except Exception as error:  # noqa: BLE001 -- one failed file is reported; the next still runs
                failure = _failure(error)
                if failure["error"] == "SIGN_IN_FAILED":
                    sign_in_failure = failure
                result = {"ok": False, "file": number, **failure}
            kept_all = kept_all and result["ok"]
            # At once, so that a run cut short still tells which files it kept.
            print(json.dumps(result), flush=True)
    finally:
        if own_api:
            await api.aclose()
    return kept_all


def main(argv=None, *, api=None) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter cloud download",
        description="Download preserved originals from your Cloud, each verified against its recorded size and digest.")
    parser.add_argument("path", nargs="?", help="The vault-relative path of one preserved original.")
    parser.add_argument(
        "--link", action="append", default=[], metavar="LINK", dest="links",
        help="The download link of a reply; repeat it for more files, all under one sign-in. Each file goes into a "
             "folder of --out named by the first 12 characters of its SHA-256.")
    parser.add_argument("--out", type=Path, default=Path("."), help="Folder that receives the files (default: current folder).")
    parser.add_argument("--overwrite", action="store_true", help="Replace the file of a vault path if it already exists.")
    add_endpoint_arguments(parser)
    args = parser.parse_args(argv)
    if (args.path is None) == (not args.links):
        parser.error("give one vault path, or one --link for each download link")
    if args.links and args.overwrite:
        parser.error("--overwrite applies to a vault path; a download by link never overwrites")
    if args.links:
        from .public_tools import DOWNLOAD_BATCH_MAX

        if len(args.links) > DOWNLOAD_BATCH_MAX:
            parser.error(f"--link takes at most {DOWNLOAD_BATCH_MAX} links in one run, as many files as one "
                         "download_files reply holds; run the command again for the rest")
    try:
        config = CloudImportClientConfig(args.mcp_url, args.api_base_url, args.oauth_client_id)
        if args.links:
            return 0 if asyncio.run(_download_links(config, args.links, args.out, api=api)) else 1
        result = asyncio.run(download_original(config, args.path, args.out, api=api, overwrite=args.overwrite))
    except Exception as error:  # noqa: BLE001 -- print a stable code, never a transport message
        print(json.dumps({"ok": False, **_failure(error)}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0

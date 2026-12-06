"""The protected executor's calls to the staging bucket for owner exports (contain-cloud-controller-compromise D4).

Only the executor holds the `executor_staging` key. Every call names `exports/<cell_id>/<export_id>.age` built here
from a validated cell and export ID, or the cell's `exports/<cell_id>/` prefix, so no caller can aim a request at
another key. The maintained S3 SDK signs and retries; its calls are blocking, so each one runs in a worker thread.
This module imports nothing from `cellctl`: the executor never depends on the controller's code (D8 direction rule).
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from botocore.auth import S3SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.client import BaseClient
from botocore.config import Config
from botocore.credentials import Credentials
from botocore.exceptions import BotoCoreError, ClientError
from botocore.session import get_session

from . import cloud_cell
from .cloud_export_protocol import PRESIGN_MAX_SECONDS

# The signing region. The staging endpoint is one S3-compatible account; cellctl signs with the same fixed region.
REGION = "us-east-1"
# Connect 2 s, read 10 s and two retries keep one call inside the routes' own deadlines. Checksums are computed
# only where an operation requires one: the S3-compatible account has refused the SDK's newer default trailers.
_CONFIG = Config(
    signature_version="s3v4", s3={"addressing_style": "path"}, connect_timeout=2, read_timeout=10,
    retries={"max_attempts": 2}, request_checksum_calculation="when_required",
    response_checksum_validation="when_required",
)
# One listing page is 1000 entries, the S3 maximum; a purge pass reads this many pages and then yields.
PURGE_PAGES = 5
_PAGE = 1000
# The headers that a signature adds. The relay sends `Range` and `Host` itself.
_SIGNATURE_HEADERS = frozenset({"authorization", "x-amz-date", "x-amz-content-sha256"})
# S3 fixes these multipart integrity errors; anything else, such as a throttle or a network failure, may heal.
_DEFINITE_COMPLETION_ERRORS = frozenset({"InvalidPart", "InvalidPartOrder", "EntityTooSmall"})
_T = TypeVar("_T")


class StorageRefused(Exception):
    """The provider's record cannot become the sealed object, and a retry does not change that."""


class StorageUnavailable(Exception):
    """The provider did not answer usably; the same call may succeed later."""


class UploadGone(Exception):
    """The multipart upload no longer exists: it completed, was aborted, or the bucket's lifecycle cancelled it."""


@dataclass(frozen=True, slots=True)
class UploadedPart:
    number: int
    size: int
    etag: str


def object_key(cell_id: str, export_id: str) -> str:
    """The one object of an export. Both IDs are validated, so the key stays inside the cell's `exports/` prefix."""
    if not re.fullmatch(cloud_cell.CELL_ID_PATTERN, cell_id) or str(uuid.UUID(export_id)) != export_id:
        raise ValueError("an export key needs a cell ID and an export UUID")
    return f"exports/{cell_id}/{export_id}.age"


def cell_prefix(cell_id: str) -> str:
    """Every object of a cell's exports. The trailing slash keeps a neighbour whose ID starts the same out of reach."""
    if not re.fullmatch(cloud_cell.CELL_ID_PATTERN, cell_id):
        raise ValueError("an export prefix needs a cell ID")
    return f"exports/{cell_id}/"


def staging_client(endpoint: str, key_id: str, key_secret: str, *, verify: str | bool = True) -> BaseClient:
    return get_session().create_client(
        "s3", endpoint_url=endpoint, region_name=REGION, aws_access_key_id=key_id, aws_secret_access_key=key_secret,
        config=_CONFIG, verify=verify,
    )


async def _blocking(call: Callable[..., _T], *arguments: Any, **keywords: Any) -> _T:
    try:
        return await asyncio.to_thread(call, *arguments, **keywords)
    except (BotoCoreError, ClientError) as error:
        raise StorageUnavailable from _content_free(error)


def _content_free(error: Exception) -> Exception:
    # A provider error can echo request parameters. The class and S3's error code say what went wrong.
    code = error.response.get("Error", {}).get("Code", "") if isinstance(error, ClientError) else ""
    return RuntimeError(f"{type(error).__name__} {code}".strip())


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


class ExportStorage:
    """The staging bucket as the executor uses it for exports."""

    def __init__(self, client: BaseClient, bucket: str, *, key_id: str, key_secret: str, endpoint: str) -> None:
        self._client, self._bucket = client, bucket
        self._credentials = Credentials(key_id, key_secret)
        self._endpoint = endpoint

    @property
    def bucket_url(self) -> httpx.URL:
        """The path-style bucket URL that the relay reads through."""
        return httpx.URL(f"{self._endpoint.rstrip('/')}/{self._bucket}")

    async def create(self, cell_id: str, export_id: str) -> str:
        """The export's multipart upload, recovering one that an earlier call created before its ID was recorded."""
        key = object_key(cell_id, export_id)
        existing = await _blocking(self._open_uploads, key)
        if existing:
            return existing[0]
        created = await _blocking(
            self._client.create_multipart_upload, Bucket=self._bucket, Key=key, ContentType="application/octet-stream",
            ServerSideEncryption="AES256",
        )
        return created["UploadId"]

    def _open_uploads(self, key: str) -> list[str]:
        pages = self._client.get_paginator("list_multipart_uploads").paginate(Bucket=self._bucket, Prefix=key)
        return [item["UploadId"] for page in pages for item in page.get("Uploads", []) if item["Key"] == key]

    def presign_part(self, cell_id: str, export_id: str, upload_id: str, part: int, *, expires_in: int) -> str:
        # No signed length: the last part is shorter, and the seal fixes every size.
        return self._client.generate_presigned_url("upload_part", Params={
            "Bucket": self._bucket, "Key": object_key(cell_id, export_id), "UploadId": upload_id, "PartNumber": part,
        }, ExpiresIn=min(expires_in, PRESIGN_MAX_SECONDS), HttpMethod="PUT")

    async def list_parts(self, cell_id: str, export_id: str, upload_id: str) -> list[UploadedPart]:
        key = object_key(cell_id, export_id)

        def read() -> list[UploadedPart]:
            pages = self._client.get_paginator("list_parts").paginate(Bucket=self._bucket, Key=key, UploadId=upload_id)
            return [UploadedPart(item["PartNumber"], item["Size"], item["ETag"]) for page in pages
                    for item in page.get("Parts", [])]

        try:
            return await asyncio.to_thread(read)
        except ClientError as error:
            if _code(error) == "NoSuchUpload":
                raise UploadGone from None
            raise StorageUnavailable from _content_free(error)
        except BotoCoreError as error:
            raise StorageUnavailable from _content_free(error)

    async def complete(self, cell_id: str, export_id: str, upload_id: str, parts: Sequence[UploadedPart]) -> str:
        """Complete the upload with exactly these parts and return the object's version ID."""
        try:
            completed = await asyncio.to_thread(
                self._client.complete_multipart_upload, Bucket=self._bucket, Key=object_key(cell_id, export_id),
                UploadId=upload_id,
                MultipartUpload={"Parts": [{"PartNumber": part.number, "ETag": part.etag} for part in parts]},
            )
        except ClientError as error:
            if _code(error) == "NoSuchUpload":
                raise UploadGone from None
            if _code(error) in _DEFINITE_COMPLETION_ERRORS:
                raise StorageRefused from None
            raise StorageUnavailable from _content_free(error)
        except BotoCoreError as error:
            raise StorageUnavailable from _content_free(error)
        version = completed.get("VersionId")
        # A bucket without versioning, or one that suspended it, names no immutable object to bind the readback to.
        if not version or version == "null":
            raise StorageRefused
        return version

    async def head(self, cell_id: str, export_id: str, version: str) -> int:
        """The byte length of one version of the export."""
        found = await _blocking(
            self._client.head_object, Bucket=self._bucket, Key=object_key(cell_id, export_id), VersionId=version,
        )
        return found["ContentLength"]

    async def reconcile_version(self, cell_id: str, export_id: str, sealed_bytes: int) -> str | None:
        """The one version of the sealed length that a completion left behind, or None when the key holds none.

        A completion whose answer was lost shows as a missing upload. More than one version, or one of another
        length, is a write that the executor did not make, and nothing in it is trusted.
        """
        key = object_key(cell_id, export_id)

        def read() -> list[tuple[str, int]]:
            pages = self._client.get_paginator("list_object_versions").paginate(Bucket=self._bucket, Prefix=key)
            return [(item["VersionId"], item["Size"]) for page in pages for item in page.get("Versions", [])
                    if item["Key"] == key]

        versions = await _blocking(read)
        if not versions:
            return None
        if len(versions) != 1 or versions[0][1] != sealed_bytes or versions[0][0] == "null":
            raise StorageRefused
        return versions[0][0]

    def presign_get(self, cell_id: str, export_id: str, version: str, *, expires_in: int) -> str:
        """A download link for the one verified version."""
        return self._client.generate_presigned_url("get_object", Params={
            "Bucket": self._bucket, "Key": object_key(cell_id, export_id), "VersionId": version,
            "ResponseContentDisposition": 'attachment; filename="exomem-export.age"',
        }, ExpiresIn=min(expires_in, PRESIGN_MAX_SECONDS))

    async def abort(self, cell_id: str, export_id: str, upload_id: str) -> None:
        try:
            await asyncio.to_thread(
                self._client.abort_multipart_upload, Bucket=self._bucket, Key=object_key(cell_id, export_id),
                UploadId=upload_id,
            )
        except ClientError as error:
            if _code(error) != "NoSuchUpload":
                raise StorageUnavailable from _content_free(error)
        except BotoCoreError as error:
            raise StorageUnavailable from _content_free(error)

    async def remove_key(self, cell_id: str, export_id: str) -> None:
        """Abort every upload of the export's key and delete every version of it, then prove both are gone."""
        key = object_key(cell_id, export_id)
        if not await _blocking(self._clear, key, True):
            raise StorageUnavailable

    async def purge_prefix(self, cell_id: str) -> bool:
        """Remove what a few pages of the cell's `exports/` prefix hold. True once the prefix is empty."""
        return await _blocking(self._clear, cell_prefix(cell_id), False)

    def _clear(self, name: str, exact: bool) -> bool:
        """Delete up to `PURGE_PAGES` listing pages of uploads and versions under `name`; True when none remain."""
        for _ in range(PURGE_PAGES):
            uploads = [
                (item["Key"], item["UploadId"])
                for item in self._client.list_multipart_uploads(Bucket=self._bucket, Prefix=name, MaxUploads=_PAGE)
                .get("Uploads", []) if not exact or item["Key"] == name
            ]
            listing = self._client.list_object_versions(Bucket=self._bucket, Prefix=name, MaxKeys=_PAGE)
            doomed = [{"Key": item["Key"], "VersionId": item["VersionId"]}
                      for item in (*listing.get("Versions", []), *listing.get("DeleteMarkers", []))
                      if not exact or item["Key"] == name]
            if not uploads and not doomed:
                return True
            for key, upload_id in uploads:
                self._client.abort_multipart_upload(Bucket=self._bucket, Key=key, UploadId=upload_id)
            if doomed:
                result = self._client.delete_objects(Bucket=self._bucket, Delete={"Objects": doomed, "Quiet": True})
                if result.get("Errors"):
                    return False
        return False

    def sign_read(self, url: str, requested_range: str) -> httpx.Headers:
        """The signature headers for one ranged GET of `url`; the relay adds `Range` and `Host` itself."""
        request = AWSRequest(method="GET", url=url, headers={"Range": requested_range})
        S3SigV4Auth(self._credentials, "s3", REGION).add_auth(request)
        return httpx.Headers([(name, value) for name, value in request.headers.items()
                              if name.lower() in _SIGNATURE_HEADERS])

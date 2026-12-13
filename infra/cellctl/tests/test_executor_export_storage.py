"""The protected executor's staging calls against a real S3-compatible store (MinIO standing in for B2).

Skipped unless CELLCTL_TEST_S3_ENDPOINT, CELLCTL_TEST_S3_ACCESS_KEY and CELLCTL_TEST_S3_SECRET_KEY name a disposable
store with versioning available. Presigned reads and the SigV4 range signature are proven by
`test_protected_export_publication.py`; this file keeps the two behaviours that only a real provider shows.
"""

from __future__ import annotations

import os
import uuid

import pytest
from evermatter.cloud_export_storage import (
    ExportStorage,
    StorageRefused,
    UploadedPart,
    UploadGone,
    staging_client,
)

ENDPOINT = os.environ.get("CELLCTL_TEST_S3_ENDPOINT")
pytestmark = pytest.mark.skipif(not ENDPOINT, reason="set CELLCTL_TEST_S3_ENDPOINT to a disposable S3 store")
CELL, NEIGHBOUR = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
PART_BYTES = 5 * 1024 * 1024  # S3's smallest part that is not the last


@pytest.fixture
def bucket():
    client = staging_client(ENDPOINT, os.environ["CELLCTL_TEST_S3_ACCESS_KEY"], os.environ["CELLCTL_TEST_S3_SECRET_KEY"])
    name = f"executor-export-{uuid.uuid4().hex[:12]}"
    client.create_bucket(Bucket=name)
    client.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})
    try:
        yield client, name
    finally:
        for page in client.get_paginator("list_object_versions").paginate(Bucket=name):
            for entry in page.get("Versions", []) + page.get("DeleteMarkers", []):
                client.delete_object(Bucket=name, Key=entry["Key"], VersionId=entry["VersionId"])
        for page in client.get_paginator("list_multipart_uploads").paginate(Bucket=name):
            for upload in page.get("Uploads", []):
                client.abort_multipart_upload(Bucket=name, Key=upload["Key"], UploadId=upload["UploadId"])
        client.delete_bucket(Bucket=name)


def _storage(client, name: str) -> ExportStorage:
    return ExportStorage(
        client, name, key_id=os.environ["CELLCTL_TEST_S3_ACCESS_KEY"],
        key_secret=os.environ["CELLCTL_TEST_S3_SECRET_KEY"], endpoint=ENDPOINT,
    )


def _keys(client, name: str, prefix: str) -> set[str]:
    versions = client.list_object_versions(Bucket=name, Prefix=prefix)
    uploads = client.list_multipart_uploads(Bucket=name, Prefix=prefix)
    return ({entry["Key"] for entry in (*versions.get("Versions", []), *versions.get("DeleteMarkers", []))}
            | {entry["Key"] for entry in uploads.get("Uploads", [])})


async def test_a_completion_whose_answer_was_lost_resolves_to_the_version_it_made_and_never_to_a_foreign_one(bucket):
    """Defect: the executor retries a completion that already succeeded, fails the export on the missing upload, or
    adopts a version that a leaked write added to the key."""
    client, name = bucket
    storage, export_id = _storage(client, name), str(uuid.uuid4())
    upload_id = await storage.create(CELL, export_id)
    parts = []
    for number, size in ((1, PART_BYTES), (2, 1024)):
        sent = client.upload_part(Bucket=name, Key=f"exports/{CELL}/{export_id}.age", UploadId=upload_id,
                                  PartNumber=number, Body=os.urandom(size))
        parts.append(UploadedPart(number, size, sent["ETag"]))
    sealed_bytes = PART_BYTES + 1024
    version = await storage.complete(CELL, export_id, upload_id, parts)

    # The answer to that completion is the thing that was lost: the next call sees no upload.
    with pytest.raises(UploadGone):
        await storage.list_parts(CELL, export_id, upload_id)
    assert await storage.reconcile_version(CELL, export_id, sealed_bytes) == version
    assert await storage.head(CELL, export_id, version) == sealed_bytes

    # A later write under the key, made with a key the executor does not hold, leaves two versions: nothing is trusted.
    client.put_object(Bucket=name, Key=f"exports/{CELL}/{export_id}.age", Body=b"leaked")
    with pytest.raises(StorageRefused):
        await storage.reconcile_version(CELL, export_id, sealed_bytes)


async def test_a_purge_removes_every_version_marker_and_upload_under_the_cell_and_nothing_under_a_neighbour(bucket):
    """Defect: the deleted tenant's ciphertext outlives its cell, or the purge reaches another cell's exports."""
    client, name = bucket
    storage = _storage(client, name)
    kept = f"exports/{NEIGHBOUR}/{uuid.uuid4()}.age"
    client.put_object(Bucket=name, Key=kept, Body=b"neighbour")
    first, second = (f"exports/{CELL}/{uuid.uuid4()}.age" for _ in range(2))
    client.put_object(Bucket=name, Key=first, Body=b"one")
    client.put_object(Bucket=name, Key=first, Body=b"two")  # a second version of the same key
    client.put_object(Bucket=name, Key=second, Body=b"three")
    client.delete_object(Bucket=name, Key=second)  # a delete marker over a live version
    client.create_multipart_upload(Bucket=name, Key=f"exports/{CELL}/{uuid.uuid4()}.age")

    assert await storage.purge_prefix(CELL) is True

    assert _keys(client, name, f"exports/{CELL}/") == set()
    assert _keys(client, name, f"exports/{NEIGHBOUR}/") == {kept}

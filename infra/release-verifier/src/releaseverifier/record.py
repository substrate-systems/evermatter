"""The cell image qualification record: read the floor and the entries, append one entry.

The record is the CellImageQualification `current` in `exomem-release-policy` (qualification-record.yaml). The
verifier's role reaches only that one object, and the record's admission policy lets the verifier add entries
and nothing else.
"""

from __future__ import annotations

import json
import re

from kubernetes import client as k8s
from kubernetes.client.exceptions import ApiException

from .versions import parse_version

_GROUP, _VERSION, _PLURAL = "release.exomem.io", "v1alpha1", "cellimagequalifications"
# Connect and read waits, in seconds. The Job's deadline is the backstop.
_REQUEST_TIMEOUT = (5, 20)
_POLICY_NAME = re.compile(r"ValidatingAdmissionPolicy '([^']+)'")


class RecordError(Exception):
    """The record could not be read or written."""


def _api_message(error: ApiException) -> str:
    try:
        return str(json.loads(error.body)["message"])
    except (ValueError, KeyError, TypeError):
        return str(error.reason)


def _refusing_policy(error: ApiException) -> str | None:
    """The admission policy a refusal names, or None. The API server names the refusing policy only
    inside the Status object's message field; `details` carries no structured name for it."""
    try:
        message = str(json.loads(error.body).get("message") or "")
    except (ValueError, TypeError):
        return None
    found = _POLICY_NAME.search(message)
    return found.group(1) if found else None


class Record:
    def __init__(self, api: k8s.CustomObjectsApi, namespace: str, name: str) -> None:
        self._api, self._namespace, self._name = api, namespace, name

    def read(self) -> tuple[str, dict[str, str]]:
        """Return the floor and the entries (repository@digest to version)."""
        try:
            spec = self._api.get_namespaced_custom_object(
                _GROUP, _VERSION, self._namespace, _PLURAL, self._name, _request_timeout=_REQUEST_TIMEOUT
            )["spec"]
            floor, images = spec["floor"], dict(spec["images"])
        except (ApiException, KeyError, TypeError, ValueError) as error:
            raise RecordError(f"the record {self._namespace}/{self._name} could not be read: {error}") from error
        if parse_version(floor) is None:
            raise RecordError(f"the record's floor {floor!r} is not a stable version")
        return floor, images

    def append(self, key: str, version: str) -> None:
        """Add one entry by merge patch. The admission policies decide whether the API server accepts it."""
        body = {"spec": {"images": {key: version}}}
        try:
            self._api.patch_namespaced_custom_object(
                _GROUP, _VERSION, self._namespace, _PLURAL, self._name, body, _request_timeout=_REQUEST_TIMEOUT
            )
        except ApiException as error:
            if _refusing_policy(error) == "exomem-release-verifier-repositories":
                hint = ("the admission policy exomem-release-verifier-repositories refused it: list the "
                        "repository in CellImageRepositorySet current as the runbook's "
                        "`Start the release verifier` step (docs/runbooks/cloud-platform-deploy.md)")
            else:
                # A full record and a refused repository both answer 422, so the hint names the first
                # when the answer does not name a policy.
                hint = ("A full record refuses every entry: raise the floor to drop the old ones "
                        "(docs/runbooks/cloud-platform-deploy.md).")
            raise RecordError(
                f"the API server refused the entry {key}: {error.status} {_api_message(error)}. {hint}"
            ) from error

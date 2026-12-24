"""The ``state.dataset`` part of the read engine's frame: what `query_dataset` decides by beside the file.

Each value comes from the function or constant that Python's own query uses, so the two cannot drift apart;
``native/read-engine/src/dataset/mod.rs`` names what it does with each.
"""

from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import Any


def dataset_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The frame's ``state.dataset``, which goes with the ``state.read`` of `read_engine_client.read_frame_state`."""
    from . import originals, privacy_log, query_compat, query_data, reserved_paths, vault
    from .collection_store import ownership

    descriptors = reserved_paths.internal_state_registry()
    return {
        # With a store bound, Python pins an original, may fetch it and records the read.
        "local": originals.binding_for(Path(vault_root)) is None,
        # A hosted runtime reserves more names.
        "hosted": privacy_log.content_private_logging_enabled(),
        "paths": {
            "device_names": sorted(name.lower() for name in vault._RESERVED_DEVICE_NAMES),  # noqa: SLF001
            "reserved": sorted({
                name.lower() for descriptor in descriptors for name in (*descriptor.exact, *descriptor.trees)
            }),
            "layers": sorted(layer.lower() for layer in ownership.layer_folders()),
        },
        "limits": {
            "file_bytes": query_data.MAX_FILE_BYTES,
            "parsed_rows": query_data.MAX_PARSED_ROWS,
            "response_bytes": query_data.MAX_RESPONSE_BYTES,
            "default_rows": query_data.DEFAULT_LIMIT,
            "max_rows": query_data.HARD_ROW_CAP,
            "inference_rows": query_data.INFERENCE_ROWS,
            "max_distinct": query_data.PROFILE_MAX_DISTINCT,
            "field_chars": csv.field_size_limit(),
        },
        "record_keys": list(query_data._COMMON_RECORD_KEYS),  # noqa: SLF001
        "date_column": query_compat.DEFAULT_DATE_COLUMN,
        "operators": sorted(query_compat.OPS),
        "default_operator": query_compat.DEFAULT_OP,
        # The engine has these as code. It refuses when Python decides by another text.
        "patterns": {
            "date_like": query_compat.DATE_LIKE.pattern,
            "number_prefix": query_compat._NUM_PREFIX.pattern,  # noqa: SLF001
            "leading_number": query_compat._LEADING_NUM.pattern,  # noqa: SLF001
            "uuid": query_compat._UUID.pattern,  # noqa: SLF001
        },
        # Whether this Python's `sum` carries the low part that a float addition loses, as it does since 3.12.
        "compensated": sum([0.1] * 10) == 1.0,
        # `document_containers`: a page with this key binds the file beside it to a container.
        "claim": "container_member",
    }

"""Which settings of the service leave a read to Python, and that no other setting decides a reply unseen.

The engine reads no setting. So a setting that changes a reply is carried in the frame, or ``read_engine_settings`` leaves
the read to Python. A setting that Python's reads begin to obey has to be put into one of the lists here.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _vault_backend import _BACKEND, _lease_environment, initialize_backend, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from test_working_set_index import _seed_structure

from evermatter import (
    capabilities,
    commands,
    context_catalogue,
    find,
    read_door_recall,
    read_door_search,
    read_engine_recall_state,
    read_engine_settings,
    working_set_index,
    working_set_runtime,
)
from evermatter.governance.principal import library_scope

#: The frame of the engine carries what each of these says.
CARRIED = {
    "EVERMATTER_RECALL_ROW_NAMES",
    "EVERMATTER_ACTIVATION_MODEL", "EVERMATTER_ACTIVATION_STANCE", "EVERMATTER_CLOUD_CELL", "EVERMATTER_CLOUD_CELL_ID",
    "EVERMATTER_CLOUD_READ_ONLY", "EVERMATTER_CONFIG_PATH", "EVERMATTER_CONNECTOR_BOUNDARY_CONFIG",
    "EVERMATTER_CONTEXT_FIT_CONFIG", "EVERMATTER_DISABLE_CLIP", "EVERMATTER_DISABLE_CORPUS_CACHE",
    "EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_GRAPH_INDEX", "EVERMATTER_DISABLE_RANKING",
    "EVERMATTER_DISABLE_REFERENTS", "EVERMATTER_HOSTED_CELL", "EVERMATTER_KB_DIRNAME",
    "EVERMATTER_METHOD_FIT_CONFIG", "EVERMATTER_MODE", "EVERMATTER_PRIMARY_VAULT_ADDRESS",
    "EVERMATTER_PRIMARY_VAULT_ID", "EVERMATTER_PRIMARY_VAULT_LABEL", "EVERMATTER_PROMINENCE", "EVERMATTER_QUIET_MODE",
    "EVERMATTER_RANKING_MODEL", "EVERMATTER_RERANKER_BACKEND", "EVERMATTER_RERANKER_MODEL", "EVERMATTER_SENSING",
    "EVERMATTER_SURFACE", "EVERMATTER_VAULT_LABEL", "EVERMATTER_VAULT_READ_ONLY",
    # The adopted weights of a search, and the pages that use raises.
    "EVERMATTER_DISABLE_RANKING_CONFIG", "EVERMATTER_DISABLE_RELEVANCE_CHECK", "EVERMATTER_DISABLE_USAGE_BOOST",
    # Whether a search may rerank unasked, and whether the engine may read the vectors.
    "EVERMATTER_CLOUD_RESOURCE_POLICY", "EVERMATTER_DEVICE", "EVERMATTER_EMBED_DEVICE", "EVERMATTER_TORCH_DEVICE",
}
#: These say where something lies, how long a read may take or how much is kept in memory, never what a reply says.
SAYS_NOTHING = {
    # How long, how much, how many and what is written beside a read.
    "EVERMATTER_ACTIVATION_BUDGET_SECONDS", "EVERMATTER_CALL_LEDGER_DIR", "EVERMATTER_CALL_LEDGER_KEEP_ROWS",
    "EVERMATTER_CALL_LEDGER_ROTATE_BYTES", "EVERMATTER_DISABLE_CALL_LEDGER", "EVERMATTER_FIND_CACHE_SIZE",
    "EVERMATTER_LOG_DIR", "EVERMATTER_LOG_LEVEL", "EVERMATTER_MCP_REQUEST_BUDGET_SECONDS",
    "EVERMATTER_PAGE_CACHE_BYTES", "EVERMATTER_PAGE_CACHE_SIZE", "EVERMATTER_PRELOAD_MODELS",
    "EVERMATTER_PRELOAD_RERANKER", "EVERMATTER_WARM_COALESCE_SECONDS", "EVERMATTER_ALLOW_NATIVE_THREAD_OVERRIDES",
    "EVERMATTER_CPU_THREADS", "EVERMATTER_DISABLE_QUERY_LOG", "EVERMATTER_MUTATION_TIMEOUT",
    "EVERMATTER_QUERY_WALL_BACKSTOP_MS", "EVERMATTER_READ_DOOR_MEMORY_MB", "EVERMATTER_READ_ENGINE_MEMORY_MB",
    "EVERMATTER_SYNC_WORKERS", "EVERMATTER_WRITER_LEASE_IDLE_SECONDS", "EVERMATTER_WRITER_LEASE_TIMEOUT",
    "EVERMATTER_WRITER_LEASE_TTL",
    # Where the state of the vault, the door and the keys of a session lie, and who owns the vault.
    "EVERMATTER_AUTH_SESSION_CONTROL_FILE", "EVERMATTER_AUTH_SESSION_KEYRING_FILE", "EVERMATTER_HOSTED_STATE_ROOT",
    "EVERMATTER_READ_DOOR_CONTROL", "EVERMATTER_WRITER_LEASE_PREFERRED", "EVERMATTER_WRITER_LEASE_TOPOLOGY",
    "EVERMATTER_COLLECTION_STORE_SYNC_ROOTS", "EVERMATTER_STATE_ROOT", "EVERMATTER_STORE_WRITE_WORKER",
    "EVERMATTER_SERVICE_ENV", "EVERMATTER_VAULT_PATH", "EVERMATTER_WRITER_LEASE_REPLICA_ID",
    "EVERMATTER_WRITER_LEASE_STATE_DIR",
    "EVERMATTER_WRITER_LEASE_TOKEN", "EVERMATTER_WRITER_LEASE_URL", "EVERMATTER_WRITER_LEASE_VAULT_ID",
    # Background work of the service.
    "EVERMATTER_DISABLE_EVENT_INDEXES", "EVERMATTER_DISABLE_RESOLVER_WARM", "EVERMATTER_OWNERSHIP_ROTATION_DAILY",
    "EVERMATTER_SYNC_DUE_STATE_WARM",
    # Only a caller without the whole vault feels it, and the engine refuses that caller.
    "EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS",
}
PAGE = "Knowledge Base/Notes/Insights/northern-corridor-hub.md"
SURFACE = capabilities.ActiveSurfaceDescriptor(
    surface="mcp", profile="product", tier2_enabled=True,
    product_commands=("activate_context", "ask_memory", "read_memory"))
PICTURES = "ask_memory for pictures"
READS: dict[str, tuple[dict[str, Any], Callable]] = {
    "activate_context": ({"turn": "What is open on the northern corridor?"}, read_engine_settings.of_a_recall),
    "ask_memory": ({"query": "northern corridor"}, read_engine_settings.of_a_search),
    PICTURES: ({"query": "northern corridor", "file_types": ["image"]}, read_engine_settings.of_a_search),
    # A page read only notes in that index that the page was read.
    "read_memory": ({"path": PAGE}, lambda: ((working_set_index.DISABLE_ENV, True),)),
}


@pytest.fixture
def store_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coordinator_url: str) -> Path:  # noqa: F811
    """A small vault in its store, with the two indexes that a recall reads."""
    for key, value in _lease_environment(tmp_path, coordinator_url).items():
        monkeypatch.setenv(key, value)
    token = _BACKEND.set("store")
    vault = tmp_path / "vault"
    try:
        initialize_backend(vault)
        _seed_structure(vault)
        prepare_vault(vault)
        stamp = working_set_runtime._key_text(find.FreshnessSnapshot(vault).projection_key("kb"))
        working_set_index.WorkingSetIndex(vault).rebuild(freshness_stamp=stamp)
        context_catalogue._fold_all(vault, stamp, "not_built")
        yield vault
    finally:
        _BACKEND.reset(token)


def settings_read(monkeypatch: pytest.MonkeyPatch, read: Callable[[], object]) -> set[str]:
    """The settings that ``read`` looks at in this thread."""
    environment, me, seen = type(os.environ), threading.get_ident(), set()
    given = environment.__getitem__

    def recorded(self, name):
        if threading.get_ident() == me and str(name).startswith("EVERMATTER_"):
            seen.add(name)
        return given(self, name)

    with monkeypatch.context() as patch:
        patch.setattr(environment, "__getitem__", recorded)
        read()
    return seen


@pytest.mark.parametrize("name", READS)
def test_no_setting_decides_a_read_that_the_engine_does_not_know_of(
    store_vault: Path, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """Catches a new setting that Python's replies obey and the engine's do not.

    It sees the settings that a read looks at, so not one that is read at import, nor one that only a search by vectors
    looks at: this suite has no model."""
    arguments, of_a_read = READS[name]
    command = next(command for command in commands.product_commands_for("mcp") if command.name == name.split()[0])
    with library_scope(), capabilities.active_surface(SURFACE):
        seen = settings_read(monkeypatch, lambda: command.leaf(store_vault, **arguments))
        left = {setting for setting, _known in of_a_read()}
    of_pictures = {"EVERMATTER_SEARCH_PICTURE_WORDS"}
    # The vault has no picture, so a search for one has nothing to rank.
    asked = of_pictures if name == PICTURES else left - of_pictures - {"EVERMATTER_VEC_BACKEND"}
    assert asked <= seen, "control: the read went as deep as the settings that it obeys"
    unknown = sorted(seen - left - CARRIED - SAYS_NOTHING)
    assert not unknown, (
        f"{name} reads {unknown}. If a value of it changes the reply, let the frame carry it or name it in "
        "read_engine_settings; if none does, add it to SAYS_NOTHING.")


@pytest.mark.parametrize(("name", "value", "of_searches"), [
    ("EVERMATTER_LEXICAL_BACKEND", "python", True),
    ("EVERMATTER_VEC_BACKEND", "sqlite-vec", True),
    ("EVERMATTER_SEARCH_PICTURE_WORDS", "on", True),
    ("EVERMATTER_DISABLE_WORKING_SET", "1", False),
    ("EVERMATTER_ACTIVATION_PACKET", "anchors", False),
    ("EVERMATTER_ACTIVATION_TURN_SLICE", "off", False),
    ("EVERMATTER_ACTIVATION_PROFILES", "off", False),
    ("EVERMATTER_ACTIVATION_SKILLS", "off", False),
    ("EVERMATTER_RECALL_RECORD_WORDS", "on", False),
])
def test_a_setting_that_the_engine_does_not_obey_leaves_the_read_to_python(
    store_vault: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str, of_searches: bool,
) -> None:
    def left_by() -> str | None:
        with library_scope(), capabilities.active_surface(SURFACE):
            return read_engine_recall_state.recall_frame_state(store_vault, {"turn": "northern corridor"})["left_by"]

    search = {"query": "northern corridor", "rerank": False}
    assert (left_by(), read_door_search.known_refusal(search)) == (None, None)
    monkeypatch.setenv(name, value)
    assert left_by() == name
    assert read_door_recall.known_refusal({"turn": "northern corridor"}) == "surface"
    assert read_door_search.known_refusal(search) == ("surface" if of_searches else None)


def test_a_message_that_is_read_in_pieces_is_left_to_python(store_vault: Path) -> None:
    """The engine reads one text by meaning, the start of a long message, so its frame tells it to leave such a recall."""
    long = "The crew stacked the old pipes by the fence and went to lunch. " * 8
    with library_scope(), capabilities.active_surface(SURFACE):
        left = [
            read_engine_recall_state.recall_frame_state(store_vault, {"turn": turn})["left_by"]
            for turn in ("northern corridor", f"{long}\nWho owns the northern corridor?")
        ]
    assert left == [None, "turn_pieces"]

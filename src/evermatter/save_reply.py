"""The save core's replies and the data the worker needs to follow a commit."""

from typing import Any, Literal

from pydantic import ConfigDict, TypeAdapter
from typing_extensions import NotRequired, TypedDict

# Rust's Reason and Refusal enums spell these tokens. The wire test checks both lists.
Refusal = Literal[
    "approval",
    "args_unported",
    "bad_frame",
    "boundary_busy",
    "busy",
    "bytes_unkept",
    "case_twin",
    "catalogue_behind",
    "citations",
    "class_scope",
    "collection_pending",
    "collection_shape",
    "commit_unknown",
    "conflict",
    "connector_boundary",
    "custody_unknown",
    "dataset_values",
    "deadline",
    "dependents",
    "derivation_behind",
    "document_field",
    "door_gone",
    "due_rows_late",
    "due_state_behind",
    "edge_check",
    "entries_behind",
    "entry_missing",
    "episode_due",
    "file_mode",
    "files_unsettled",
    "governance",
    "graph_behind",
    "handshake_required",
    "held_fs",
    "identity_mismatch",
    "image_lane",
    "index_behind",
    "index_building",
    "index_missing",
    "index_value",
    "journal",
    "lineage_owed",
    "links_behind",
    "log_rotation",
    "memory_grant",
    "move_pending",
    "name_rule",
    "name_unresolved",
    "no_ids",
    "no_lease",
    "not_followed",
    "not_owner",
    "not_ported",
    "page_unported",
    "path_failed",
    "path_held",
    "pending_writes",
    "policy_change",
    "projected_links",
    "projection_behind",
    "question_too_long",
    "registry_behind",
    "registry_skew",
    "replaced",
    "reranker",
    "reserved_tree",
    "rows_outdated",
    "saves_pending",
    "shape_history",
    "skills_behind",
    "sqlite_unfixed",
    "store_closed",
    "store_diverged",
    "store_error",
    "store_schema",
    "surface",
    "token_old",
    "token_used",
    "turn_busy",
    "unit_links",
    "units_behind",
    "unplaced",
    "upkeep_due",
    "vault_layout",
    "vector_lane",
    "vectors_behind",
    "version_mismatch",
    "warming",
]
Status = Literal["saved", "answered", "refused", "unsettled"]


class Closed(TypedDict):
    __pydantic_config__ = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Timings(Closed):
    wall_ms: float
    cpu_ms: float
    wait_ms: float
    turn_ms: float
    turn_cpu_ms: float
    derive_ms: float


class Terminal(Closed):
    _terminal: Literal["exomem.mutation-terminal"]
    version: Literal[1]
    ok: Literal[True]
    state: Literal["committed"]
    status: Literal["committed"]
    terminal: Literal[True]
    mutated: Literal[True]
    request_id: str
    receipt_id: str | None
    idempotency_key: NotRequired[str]
    warnings_count: int
    # The leaf carries the public command's result, including vault-defined fields and records.
    leaf_result: dict[str, Any]
    path: NotRequired[str]
    paths: NotRequired[list[str]]
    _worker_advice_unavailable: NotRequired[Literal["advice_skipped", "records_routing_unverified"]]


class Pages(Closed):
    wrote: list[str]
    created: list[str]
    governed: str | None


class NoteAdvice(Closed):
    advice_skipped: list[str]
    page_ref: str
    named_before: NotRequired[list[str]]


class RowAdvice(Closed):
    advice_skipped: list[str]


class Row(Closed):
    row_saved: str
    collection_made: NotRequired[str | None]


class Read(Closed):
    read: str


class Log(Closed):
    tool: str
    cited_sources: list[str]


class Logged(Closed):
    logged: Log


class Episode(Closed):
    client: str | None
    about: list[str]
    decided: int
    revisions: list[str]


class Recorded(Closed):
    episode_recorded: Episode


Intent = Pages | NoteAdvice | RowAdvice | Row | Read | Logged | Recorded


class Reply(Closed):
    id: str
    token: str
    status: Status
    reason: Refusal | None
    field: str | None
    unplaced: list[str]
    skew: str | None
    reply: dict[str, Any] | None
    terminal: Terminal | None
    intents: list[Intent]
    revision: int | None
    timings: Timings


REPLY = TypeAdapter(Reply)

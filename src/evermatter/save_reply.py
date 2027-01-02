"""The save core's replies and the data the worker needs to follow a commit."""

from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, TypeAdapter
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
    "derivation_failed",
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
    "history_unported",
    "identity_mismatch",
    "image_lane",
    "index_behind",
    "index_building",
    "index_missing",
    "index_value",
    "journal",
    "lineage_owed",
    "link_case",
    "link_correction",
    "link_escaped",
    "link_page",
    "link_place",
    "link_vocabulary",
    "linking_pages",
    "links_behind",
    "log_rotation",
    "looked_before",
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
    "people_depth",
    "people_store",
    "people_unknown",
    "people_unported",
    "policy_change",
    "projected_links",
    "projection_behind",
    "question_literal_limit",
    "question_nul",
    "question_numeric_cue",
    "question_stemmer",
    "question_too_long",
    "question_unicode_version",
    "recall_deadline_unported",
    "recall_language_unavailable",
    "registry_behind",
    "registry_skew",
    "replaced",
    "reranker",
    "reserved_tree",
    "rows_outdated",
    "saves_pending",
    "search_limit_unported",
    "search_more_unported",
    "search_rest_args_unported",
    "search_rest_links_unported",
    "shape_history",
    "side_file",
    "skills_behind",
    "sources_removed",
    "sqlite_unfixed",
    "statement_removed",
    "store_closed",
    "store_diverged",
    "store_error",
    "store_schema",
    "surface",
    "title_names",
    "token_old",
    "token_used",
    "turn_busy",
    "unit_links",
    "unit_search_unported",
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
    #: The old and the new path of the page that a move took.
    moved: NotRequired[list[Annotated[list[str], Field(min_length=2, max_length=2)]]]
    #: The pages of `wrote` that keep every byte: only the relations of their observations changed.
    kept: NotRequired[list[str]]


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


class Binned(Closed):
    binned: str
    #: The page in the bin that tells of the deleted one.
    beside: str


class Unbinned(Closed):
    unbinned: str
    beside: str


class Promotion(Closed):
    kind: str
    subjects: list[dict[str, Any]]


class Promoted(Closed):
    promoted: list[Promotion]


class Registry(Closed):
    name: str
    # The registry of projects keeps no versions, and no key of it is a promotion.
    version: NotRequired[str]
    added: NotRequired[list[str]]
    rendered: NotRequired[str]


class RegistrySaved(Closed):
    registry_saved: Registry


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


Intent = Pages | NoteAdvice | RowAdvice | Row | Read | Binned | Unbinned | Promoted | RegistrySaved | Logged | Recorded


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

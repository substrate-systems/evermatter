"""The registered read surface must answer from one store snapshot, without projections.

OpenSpec make-vault-store-canonical 3.1/3.2. Unlike a sampled graph check, the coverage
check fails when the command registry gains a reader without a representative invocation.
Mixed commands enter through their registered read selectors and the dispatcher's classifier.
"""

from __future__ import annotations

import base64
import copy
import datetime as dt
import hashlib
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_collection_store_writer import manifest_path, manifest_text
from test_context_catalogue import _built as built_catalogue
from test_deferred_write_advisory import _prepare_custody as prepare_advisory_custody
from test_episode_memory_command import KEY as EPISODE
from test_episode_memory_command import _record as record_episode
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_name_drift import without_scan_time
from test_vault_store_graph_readers import (
    CLAIM,
    LAMP,
    UNIT_PAGES,
    comparable_graph,
    record_store_reads,
    write_pages,
)
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_readers import EXTERNAL, SENTINEL, restrict_external

from evermatter import (
    attention,
    commands,
    context_refs,
    curation,
    derived_receipts,
    epistemic_graph,
    find,
    freshness,
    lexstore,
    listing_cache,
    plan_progress,
    record_formats,
    schema,
    semantic_contract,
    semantic_writes,
    supersession_candidates,
    temporal,
    working_set_runtime,
)
from evermatter import vault as vaults
from evermatter.cli_ops import OpError
from evermatter.collection_store import import_modes
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.collection_store.import_operation import OPERATION as IMPORT_OPERATION
from evermatter.governance import egress, operations
from evermatter.governance.principal import request_scope
from evermatter.governance.transaction import GovernanceError
from evermatter.vault_store import mode, ownership, read
from evermatter.writer_lease import invoke_command

pytestmark = pytest.mark.timeout(180)

SOURCE = "Knowledge Base/Sources/Beacon Survey.md"
DATA = "Knowledge Base/Records/dataset/readings.csv"
SECRET = "Knowledge Base/Notes/Secret Log.md"
DATASET = "Knowledge Base/Records/dataset/_collection.md"
PLANNING = manifest_path("planning")
LAMP_SURVEY = "Knowledge Base/Notes/Insights/Lamp Survey.md"
#: A page on one topic, and an earlier standing choice on that topic that a new decision on the page lists as a candidate.
LANTERN_CARE = "Knowledge Base/Notes/Insights/Lantern Care.md"
LANTERN_RULE = "Knowledge Base/Notes/Insights/Lantern Rule.md"
LANTERN_RULE_LINE = "Light the lantern at dusk."

# Each key names one read-only invocation that the registry declares (see `invocation_key`).
# Each sample reaches that reader, rather than deliberately failing input validation. Media,
# operational status and lookups of absent control-plane state may legitimately refuse.
SAMPLES = {
    "served_context": {},
    "read_agenda": {},
    "session_profile": {},
    "configure_memory:inspect": {"action": "inspect"},
    "coordination_status": {},
    "inspect_captured_sources": {"system": "archive"},
    "inspect_capture_erasure_policy": {"system": "archive"},
    "inspect_name_drift": {},
    "inspect_source_url": {"url": "https://example.test/posts/1"},
    "remove_source": {"source": SOURCE},
    "bootstrap": {},
    "search": {"query": "lighthouse"},
    "fetch": {"id": CLAIM},
    "find": {"query": "lighthouse", "rerank": False},
    "suggest_links": {"path": CLAIM},
    "graph_context": {"path": CLAIM, "depth": 2},
    "viewer_map": {},
    "suggest_relations": {"path": CLAIM},
    "audit": {},
    "attention": {},
    "review_item_context": {"ref": "$review"},
    "overview": {"path": "Knowledge Base/Notes"},
    "evolution": {"query": "lighthouse"},
    "provenance_report": {"path": CLAIM},
    "propose_compilation": {"sources": [SOURCE]},
    "get": {"path": CLAIM, "links": True},
    # A standing decision on a page whose subject holds an earlier one, so the preview also reads its candidates.
    "observe_memory:validate": {
        "operation": "validate", "path": LANTERN_CARE, "category": "decision",
        "content": "Keep the lighthouse lantern lit.",
    },
    "observe_memory:supersede": {
        "operation": "supersede", "path": LAMP, "unit": "oil", "category": "claim",
        "content": "The lighthouse lamp burns kerosene.", "reason": "The keepers switched fuel.",
        "validate_only": True,
    },
    "observe_memory:assess": {
        "operation": "assess", "path": LAMP, "unit": "oil", "verdict": "confirmed",
        "reason": "The cask count agrees.", "validate_only": True,
    },
    "observe_memory:remove": {
        "operation": "remove", "path": LAMP, "unit_ref": "$oil", "reason": "The keepers no longer burn oil.",
        "validate_only": True, "expected_hash": "$hash", "expected_fingerprint": "$fingerprint",
    },
    # A relocation previews with validate_only: the destination page and the home unit's reference.
    "observe_memory:move": {
        "operation": "move", "path": LAMP_SURVEY, "unit_ref": "$oil", "reason": "Keep the claim with the survey.",
        "validate_only": True,
    },
    "observe_memory:embed": {
        "operation": "embed", "path": LAMP_SURVEY, "unit_ref": "$oil", "reason": "Show the claim in the survey.",
        "validate_only": True,
    },
    "query_data": {"path": DATA},
    "list_directory": {"path": "Knowledge Base/Notes", "recursive": True},
    "list_trash": {},
    "memory_settings": {},
    "manage_faces:status": {"action": "status"},
    # A pack preview names a stored zip; this one is absent, so both modes prove the same refusal. The preview's reads
    # of a real pack through the store are proved by test_domain_packs_surface.
    "manage_packs:list": {"action": "list"},
    "manage_packs:preview": {"action": "preview", "source": {"zip": "Knowledge Base/Evidence/packs/absent.zip"}},
    "list_inbound_links": {"target": CLAIM},
    "schema_memory:infer": {"operation": "infer", "subject": "categories"},
    "schema_memory:validate": {"operation": "validate", "subject": "categories"},
    "schema_memory:diff": {"operation": "diff", "subject": "categories"},
    "schema_memory:inventory": {"operation": "inventory", "subject": "workflow-contracts"},
    "schema_memory:inspect": {"operation": "inspect", "subject": "relations"},
    "schema_memory:resolve": {
        "operation": "resolve", "subject": "workflow-contracts",
        "context": {"project": "lighthouse", "domain": None, "activity": None},
    },
    "schema_memory:preview": {
        "operation": "preview", "subject": "workflow-contracts",
        "proposal": {
            "type": "workflow-contract", "contract_id": "6f1c2ec5-7f14-4ce8-a54e-f94c8c95c378",
            "schema_version": 1, "key": "lantern-watch", "title": "Lantern Watch",
            "lifecycle": "active", "scope": {"projects": [], "domains": [], "activities": []},
            "planning": {"mode": "standalone"}, "companions": [],
            "capture": {"durable_intent": "explicit", "observed_outcomes": "explicit"},
            "planning_transition": "explicit-only",
        },
    },
    "schema_memory:resolve-entity-type": {
        "operation": "resolve-entity-type", "subject": "entity-types",
        "query": "lighthouse", "requested_type": "Lighthouse",
    },
    "schema_memory:propose-relation": {
        "operation": "propose-relation", "subject": "relations",
        "proposal": {
            "requested_label": "illuminates", "parent": "relates_to",
            "description": "A light source that lights another thing.", "direction": "directed",
        },
    },
    "schema_memory:census": {"operation": "census", "subject": "relations"},
    "schema_memory:propose": {"operation": "propose", "subject": "categories", "proposal": {}},
    "schema_memory:history": {"operation": "history", "subject": "context-roles"},
    "schema_memory:preview-binding": {"operation": "preview-binding", "target": "https://example.com/acme/lantern.git"},
    "record_memory:describe": {"action": "describe"},
    "record_memory:validate": {
        "action": "validate", "manifest_path": "Knowledge Base/Records/Harbour/_collection.md",
        "manifest_text": manifest_text("records").replace("markdown-items", "sqlite"),
    },
    "record_memory:inspect": {"action": "inspect", "collection": DATASET},
    "record_memory:query": {"action": "query", "collection": DATASET},
    "record_memory:find_title": {"action": "find_title", "collection": DATASET, "title": "Harbour"},
    "record_memory:import:preview": {
        "action": "import", "collection": DATASET, "import_request": {"mode": "preview"},
    },
    "record_memory:import:status": {
        "action": "import", "collection": DATASET, "import_request": {"mode": "status"},
    },
    "record_memory:history": {"action": "history", "collection": DATASET, "item_key": "r-001"},
    "plan_memory:inspect": {"action": "inspect"},
    "plan_memory:validate": {
        "action": "validate", "manifest_path": "Knowledge Base/Planning/Harbour/_collection.md",
        "manifest_text": manifest_text("planning").replace("markdown-items", "sqlite"),
    },
    "plan_memory:query": {"action": "query", "collection": PLANNING},
    "plan_memory:history": {"action": "history", "collection": PLANNING, "plan_id": "missing"},
    "get_video_frames": {"path": "Knowledge Base/Notes/diagram.bin"},
    # This is the whole recall_context operation, through its registered execution name.
    "activate_context": {"turn": "What do we know about the lighthouse lantern?", "max_chars": 8000},
    "episode_memory:inspect": {"action": "inspect", "episode": EPISODE},
    "episode_memory:material": {
        "action": "material", "episode": EPISODE, "input_revision": 1, "material_key": "missing",
    },
    "episode_memory:candidates": {"action": "candidates", "episode": EPISODE},
    "episode_memory:coverage": {"action": "coverage", "episode": EPISODE},
    "ask_memory": {"query": "lighthouse", "rerank": False},
    "read_memory": {"path": CLAIM, "links": True},
    "browse_memory": {"path": "Knowledge Base/Notes", "mode": "list", "limit": 5},
    "compile_source": {"sources": [SOURCE]},
    "process_media:status": {"operation": "status", "path": "Knowledge Base/Notes/diagram.bin"},
    "review_memory:attention": {"mode": "attention"},
    "review_memory:activation": {"mode": "activation"},
    "review_memory:item": {"mode": "item", "ref": "$review"},
    "review_memory:audit": {"mode": "audit"},
    "review_memory:dispositions": {"mode": "dispositions"},
    "review_memory:provenance": {"mode": "provenance", "path": CLAIM},
    "review_memory:evolution": {"mode": "evolution", "query": "lighthouse"},
    "review_memory:compilation": {"mode": "compilation", "sources": [SOURCE.removesuffix(".md")]},
    "review_memory:stale": {"mode": "stale"},
    "review_memory:contradiction": {"mode": "contradiction"},
    "review_memory:unprocessed-sources": {"mode": "unprocessed-sources"},
    "review_memory:relation-debt": {"mode": "relation-debt"},
    "review_memory:relation-queue": {"mode": "relation-queue"},
    "review_memory:adoption": {"mode": "adoption"},
    "review_memory:upkeep": {"mode": "upkeep"},
    "review_memory:plan-progress": {"mode": "plan-progress"},
    "review_memory:write-advisory-result": {
        "mode": "write-advisory-result", "ref": "$advisory",
    },
    "review_memory:queued-write": {"mode": "queued-write"},
    "review_memory:procedure_approvals": {"mode": "procedure_approvals"},
    "review_memory:held": {"mode": "held"},
    "review_memory:vocabulary": {"mode": "vocabulary"},
    "connect_memory:suggest-links": {"operation": "suggest-links", "path": CLAIM},
    "connect_memory:suggest-relations": {"operation": "suggest-relations", "path": CLAIM},
    "connect_memory:context": {"operation": "context", "path": LAMP, "depth": 2},
    "connect_memory:graph-context": {"operation": "graph-context", "path": CLAIM, "depth": 2},
    "connect_memory:inbound-links": {"operation": "inbound-links", "target": CLAIM},
    "connect_memory:resolve-entity": {"operation": "resolve-entity", "name": "Tide"},
    "connect_memory:resolve-relation": {
        "operation": "resolve-relation", "path": CLAIM, "query": "supports",
    },
    "adopt_vault:scan-only": {"mode": "scan-only", "path": "Knowledge Base/Notes"},
    "adoption_studio:status": {"action": "status", "run_id": "missing"},
    "adoption_studio:work-item": {"action": "work-item", "run_id": "missing"},
    "maintain_memory:audit": {"mode": "audit"},
    "maintain_memory:fix": {"mode": "fix"},
    "maintain_memory:reconcile": {"mode": "reconcile", "dry_run": True},
    "maintain_memory:backfill-ids": {"mode": "backfill-ids"},
    "maintain_memory:capture-metadata": {"mode": "capture-metadata"},
    "maintain_memory:convert-originals": {"mode": "convert-originals"},
    "maintain_memory:markdown-originals": {"mode": "markdown-originals"},
    "maintain_memory:rewrite-identity": {"mode": "rewrite-identity"},
    "maintain_memory:rollback-identity": {"mode": "rollback-identity"},
    "maintain_memory:maintenance-job": {"mode": "maintenance-job"},
    "maintain_memory:structured-files": {"mode": "structured-files", "collection": DATASET},
    "maintain_memory:tag-variants": {"mode": "tag-variants"},
    "maintain_memory:path-variants": {"mode": "path-variants"},
    "maintain_memory:collections-store": {"mode": "collections-store"},
    "maintain_memory:collections-store-adopt-local": {"mode": "collections-store-adopt-local"},
    "maintain_memory:collections-store-export": {"mode": "collections-store-export"},
    "maintain_memory:collections-cutover": {"mode": "collections-cutover"},
    "maintain_memory:curation:work-item": {
        "mode": "curation", "curation_action": "work-item", "paths": [CLAIM],
    },
    "maintain_memory:curation:preview": {
        "mode": "curation", "curation_action": "preview", "run_id": "cur-20260101-000000000000",
    },
    "maintain_memory:curation:status": {
        "mode": "curation", "curation_action": "status", "run_id": "cur-20260101-000000000000",
    },
    "manage_memory_file:list": {"operation": "list", "path": "Knowledge Base/Notes"},
    "manage_memory_file:create": {
        "operation": "create", "validate_only": True, "path": "Knowledge Base/Notes/Harbour Plan.md",
        "content": "---\ntitle: Harbour Plan\ntype: note\n---\n# Harbour Plan\n\nLight the lantern.\n",
    },
    "manage_memory_file:append": {
        "operation": "append", "validate_only": True, "path": CLAIM,
        "content": "\nThe keeper adds oil at dusk.\n",
    },
    "manage_memory_file:move": {
        "operation": "move", "validate_only": True, "old_path": CLAIM,
        "new_path": "Knowledge Base/Notes/Archive/Lantern Claim.md",
    },
    "manage_memory_file:trash-list": {"operation": "trash-list"},
    "manage_memory_file:classify": {
        "operation": "classify", "validate_only": True, "path": SOURCE, "sensitivity": ["identity"],
        "reason": "The survey names the keeper",
    },
    "manage_memory_file:propose-reclassification": {
        "operation": "propose-reclassification", "path": SOURCE, "source_kind": "article",
    },
    "query_dataset": {"path": DATA},
    "read_media": {"path": "Knowledge Base/Notes/diagram.bin"},
    # Refused before a request: a test asks no public site, and the search reads no page.
    "search_public_transcripts": {"topic": "tides", "platform": "nowhere"},
    "read_public_page": {"looking_for": "tides"},
    # A test process holds no private signing authority, so each page names its refusal in the reply.
    "transfer_artifact:download": {"operation": "download", "artifacts": ["Knowledge Base/Notes/diagram.bin"]},
    "transfer_artifact:status": {"operation": "status", "status": "upload-0000000000000000"},
    "observe_transfer": {},
    "govern_memory:list": {"operation": "list"},
    "govern_memory:explain": {"operation": "explain", "audience": "external", "path": SECRET},
    "govern_memory:simulate": {"operation": "simulate", "audience": "external", "paths": [CLAIM, SECRET]},
    "govern_memory:vocabulary-request": {"operation": "vocabulary-request", "vocabulary_request_id": "missing"},
    "govern_memory:vocabulary-status": {"operation": "vocabulary-status"},
    "remember": {
        "validate_only": True, "title": "Lantern Routine", "slug": "lantern-routine",
        "content": "## Observations\n\n- [finding] Check the lantern before dusk.\n",
        "draft_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    },
    "edit_memory": {
        "validate_only": True, "path": CLAIM, "why": "Clarify the lantern observation",
        "operation": {"kind": "replace_string", "old_string": "burns all night", "new_string": "stays lit all night"},
    },
    "replace_memory": {
        "validate_only": True, "old_path": CLAIM, "title": "Lantern Claim Revised",
        "slug": "lantern-claim-revised",
        "content": "## Observations\n\n- [finding] The lantern burns until dawn.\n",
        "draft_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    },
    "read_guarded_note": {"path": CLAIM},
    "create_guarded_note": {
        "validate_only": True, "title": "Lantern Watch", "slug": "lantern-watch",
        "text": "## Observations\n\n- [finding] Trim the wick at dusk.\n",
        "draft_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
    },
    "supersede_guarded_note": {
        "validate_only": True, "path": CLAIM, "expected_hash": "$hash", "note_type": "insight",
        "title": "Lantern Claim Guarded", "slug": "lantern-claim-guarded",
        "text": "## Observations\n\n- [finding] The lantern burns until first light.\n",
        "draft_id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
    },
}

# Path-only raw authorizers cannot resolve a tag scope without parsing. These command
# protocol names and invocation keys use a path policy so their successful reads run; both
# policies hide the same two pages. The other samples retain the tag policy's frontmatter-dependent decisions.
PATH_POLICY_SAMPLES = frozenset({
    "compile_source", "propose_compilation", "query_data", "query_dataset",
    "get_video_frames", "read_media", "process_media", "episode_memory",
    "record_memory", "plan_memory",
    "remember", "edit_memory", "replace_memory", "review_memory:compilation",
    "read_guarded_note", "create_guarded_note", "supersede_guarded_note",
})

# These protocol errors are legitimate local reads of unavailable media/control-plane state.
# A test process serves no collection store and holds no verified authorization session, so
# store-routed collections and the vocabulary authority answer with their refusal here.
# Every caller may see the untagged CSV dataset collection; structured-files refuses it as non-Markdown storage.
OWNER_REFUSALS = {
    "manage_packs:preview": "PACK_SOURCE_NOT_FOUND:",
    "remove_source": "SOURCE_REMOVAL_UNAVAILABLE:",
    "get_video_frames": "NOT_A_VIDEO:",
    "read_media": "NOT_A_VIDEO:",
    "search_public_transcripts": "UNKNOWN_PLATFORM:",
    "read_public_page": "PUBLIC_PAGES_UNAVAILABLE:",
    "adoption_studio:status": "RUN_NOT_FOUND:",
    "adoption_studio:work-item": "RUN_NOT_FOUND:",
    "maintain_memory:curation:preview": "CURATION_RUN_NOT_FOUND:",
    "maintain_memory:curation:status": "CURATION_RUN_NOT_FOUND:",
    "maintain_memory:structured-files": "UNSUPPORTED_STORAGE:",
    "record_memory:import:preview": "IMPORT_UNAVAILABLE:",
    "record_memory:import:status": "IMPORT_UNAVAILABLE:",
    "plan_memory:query": "COLLECTION_NOT_FOUND:",
    "plan_memory:history": "COLLECTION_NOT_FOUND:",
    "govern_memory:vocabulary-request": "VOCABULARY_AUTHORITY_UNAVAILABLE:",
    "govern_memory:vocabulary-status": "VOCABULARY_AUTHORITY_UNAVAILABLE:",
    "observe_transfer": "CLOUD_GATEWAY_REQUIRED:",
    # A unit relocates only in a store-mode vault, so file mode refuses its preview; the store answer is the baseline.
    "observe_memory:move": "UNIT_STORE_MODE_REQUIRED:",
    "observe_memory:embed": "UNIT_STORE_MODE_REQUIRED:",
}
#: The samples whose store answer is their baseline, because file mode refuses them.
STORE_ONLY = frozenset({"observe_memory:move", "observe_memory:embed"})


class ReadSurfaceViolation(AssertionError):
    """A recorded store contract failure, distinct from a bad sample or setup."""


def _sub_selector(command_name, selector_value, adapter):
    """A further registry that the classifier reads for one selector value, as (argument path, values).

    `invocation_is_read_only` reads three: governance operations, curation actions and import modes.
    The classifier does not expose them as data, so a fourth fails
    `test_the_inventory_knows_each_registry_that_the_classifier_reads` until it is listed here.
    """
    if command_name == "maintain_memory" and selector_value == "curation":
        return ("curation_action",), sorted(curation.READ_ONLY_ACTIONS)
    if adapter == "import-conditional":
        return ("import_request", "mode"), sorted(import_modes.READ_ONLY_MODES)
    return None


def registered_read_invocations():
    """Every read-only invocation that the registry declares, keyed as `invocation_key` names it.

    A command without a selector is one invocation when it reads. A mixed command contributes
    each selector value that is not a mutation, split by the classifier's further registries.
    """
    found = {}
    selectors = egress.selector_registry()
    for command in (*commands.COMMANDS, *commands.PRODUCT_COMMANDS):
        name = command.name
        selector = egress.selector_for_command(name)
        if name == "govern_memory":
            keys = [f"{name}:{value}" for value in operations.OPERATION_SPECS if operations.is_read_only(value)]
        elif selector is None:
            reads = command.read_only or commands.invocation_is_read_only(command, {"validate_only": True})
            keys = [name] if reads else []
        else:
            keys = []
            for value, adapter in selectors[(name, selector)].items():
                further = _sub_selector(name, value, adapter)
                if further is not None:
                    keys.extend(f"{name}:{value}:{sub}" for sub in further[1])
                elif adapter != "mutation":
                    keys.append(f"{name}:{value}")
        found.update(dict.fromkeys(keys, command))
    return found


def invocation_key(command, arguments):
    """The registry name of the invocation that `arguments` select."""
    name = command.name
    if name == "govern_memory":
        return f"{name}:{arguments['operation']}"
    selector = egress.selector_for_command(name)
    if selector is None:
        return name
    value = arguments[selector]
    further = _sub_selector(name, value, egress.selector_registry()[(name, selector)][value])
    if further is None:
        return f"{name}:{value}"
    sub = arguments
    for part in further[0]:
        sub = sub[part]
    return f"{name}:{value}:{sub}"


READ_INVOCATIONS = registered_read_invocations()


def test_every_registered_read_invocation_has_a_read_only_sample():
    """A reader that the registry gains without a sample fails here, before any store comparison."""
    assert set(READ_INVOCATIONS) == set(SAMPLES)
    for key, arguments in SAMPLES.items():
        command = READ_INVOCATIONS[key]
        assert invocation_key(command, arguments) == key
        assert commands.invocation_is_read_only(command, arguments), key


class _RecordedArguments(dict):
    """Invocation arguments that record each name the classifier reads."""

    def __init__(self, values):
        super().__init__(values)
        self.read = set()

    def get(self, key, default=None):
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.read.add(key)
        return super().__contains__(key)


#: The arguments that the classifier's selector adapters read (`invocation_is_read_only`). The
#: adapters are a closed set that the selector registry declares; a new one names its flag here.
ADAPTER_ARGUMENTS = frozenset({"validate_only", "save", "dry_run", "apply", "path", "query", "family"})


def test_the_inventory_knows_each_registry_that_the_classifier_reads(monkeypatch):
    """A selector value whose classification reads a further argument splits by a registry that
    the inventory must list, or it samples one of that registry's values and skips the rest. An argument
    that only `invocation_writes_outside_writer` reads selects a write that skips the lease, not a read."""
    # A write that skips the writer lease is still a write: it is outside the read surface. Patching its
    # check out records only the reads that the read-only classification itself makes.
    monkeypatch.setattr(commands, "invocation_writes_outside_writer", lambda command, kwargs: False)
    selectors = egress.selector_registry()
    for command in (*commands.COMMANDS, *commands.PRODUCT_COMMANDS):
        selector = egress.selector_for_command(command.name)
        if selector is None or command.name == "govern_memory":  # its operations are enumerated
            continue
        for value, adapter in selectors[(command.name, selector)].items():
            arguments = _RecordedArguments({selector: value})
            commands.invocation_is_read_only(command, arguments)
            further = arguments.read - {selector} - ADAPTER_ARGUMENTS
            listed = _sub_selector(command.name, value, adapter)
            assert further == ({listed[0][0]} if listed else set()), f"{command.name}:{value} reads {further}"


def clear_reader_caches(root):
    find.clear_cache()
    find.evict_resolver_caches(root)
    vaults.clear_inbound_index()
    working_set_runtime.reset_caches_for_tests()


@pytest.fixture
def validation_clock(monkeypatch):
    """Compare identical prospective writes, including their history and transition identity."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            instant = cls(2026, 1, 1, tzinfo=UTC)
            return instant.replace(tzinfo=None) if tz is None else instant.astimezone(tz)

    monkeypatch.setattr(temporal, "now", lambda: Clock.now(UTC))
    monkeypatch.setattr(semantic_writes, "dt", SimpleNamespace(**{**vars(dt), "datetime": Clock}))
    # A record query and a plan progress report date their answers.
    for module in (record_formats, plan_progress):
        monkeypatch.setattr(module, "dt", SimpleNamespace(**{**vars(dt), "datetime": Clock}))
    monkeypatch.setattr(semantic_writes, "uuid", SimpleNamespace(
        **{**vars(semantic_writes.uuid), "uuid4": lambda: UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")}
    ))


def answer(command, root, arguments, source_schema, *, store=False):
    injected = (root, source_schema) if command.needs_schema else (root,)
    try:
        value = invoke_command(command, *injected, **arguments)
    # A store refusal carries a stable code, as a protocol error and a governance refusal do.
    except (ValueError, OpError, CollectionStoreError, GovernanceError) as error:
        return {"refusal": type(error).__name__, "reason": str(error)}
    except Exception as error:
        if not store:
            raise  # A broken file-mode sample cannot establish the comparison.
        return {"exception": type(error).__name__, "reason": str(error)}
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.loads(json.dumps(value, default=str))


def comparable(value, *, inbound_links=False, prospective_relationships=False, graph_root=None):
    """Normalize response identity fields, retaining the content of a continuity token.

    The viewer's observed_at dates one observation. recall_context's
    served_context_id, generation.freshness_key and generation.index_generation identify
    backend snapshots; budget.serialized_chars includes their variable-length encoding.
    Only minted_ns, thread, thread_ns and mac vary per call in the decoded continuity.
    A reason's meta.scanned_at dates the scan behind it, and a store read after migration scans
    again (`without_scan_time`). A store status's listing cache as_of dates the status call.
    """
    result = without_scan_time(copy.deepcopy(value))
    if not isinstance(result, dict):
        return result
    result.pop("observed_at", None)
    result.pop("served_context_id", None)
    store = result.get("vault_store")
    if isinstance(store, dict) and isinstance(store.get("listing_cache"), dict):
        store["listing_cache"].pop("as_of", None)
    token = result.get("continuity")
    if token:
        payload = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        for field in ("minted_ns", "thread", "thread_ns", "mac"):
            payload.pop(field, None)
        result["continuity"] = payload
    generation = result.get("generation")
    if isinstance(generation, dict):
        generation.pop("freshness_key", None)
        generation.pop("index_generation", None)
    if "budget" in result:
        result["budget"].pop("serialized_chars", None)
    if graph_root is not None and "graph" in result:
        result["graph"] = comparable_graph(graph_root, result["graph"])
    if result.get("operation") in ("move", "embed") and "transition_token" in result:
        # Each relocation preview mints a fresh transition id and time, so only the rest of its answer compares.
        for container in (result, result.get("semantic") or {}):
            for field in ("transition_token", "transition_hash", "relation_review_hash"):
                container.pop(field, None)
    if prospective_relationships and "unit_ref" in result:
        # Each preview allocates a fresh ID for its proposed row.
        facts = result["semantic"]["contract_result"]["relation_disposition"]["qualifying_facts"]
        for fact in facts:
            if fact["logical_source_ref"] == result["unit_ref"]:
                fact.pop("identity", None)
        facts.sort(key=lambda fact: json.dumps(fact, sort_keys=True))
    if inbound_links:
        for container in (result, result.get("links")):
            if isinstance(container, dict) and isinstance(container.get("inbound"), list):
                # canonical-vault-store specifies path order for store links and walk order for files.
                container["inbound"] = sorted(
                    container["inbound"], key=lambda row: json.dumps(row, sort_keys=True),
                )
    return result


def test_comparison_ignores_only_inbound_order_and_keeps_duplicate_links():
    """Filesystem walk order must not produce false parity failures or hide a missing link."""
    first = {"path": "Notes/First.md", "line_number": 2}
    second = {"path": "Notes/Second.md", "line_number": 5}
    answer = {"links": {"inbound": [first, second, first]}, "hits": [first, second]}
    reordered = {"links": {"inbound": [second, first, first]}, "hits": [first, second]}
    assert comparable(answer, inbound_links=True) == comparable(reordered, inbound_links=True)
    reordered["links"]["inbound"].pop()
    assert comparable(answer, inbound_links=True) != comparable(reordered, inbound_links=True)
    reordered["links"]["inbound"].append(first)
    reordered["hits"].reverse()
    assert comparable(answer, inbound_links=True) != comparable(reordered, inbound_links=True)


def test_comparison_ignores_only_when_a_reason_was_scanned():
    """A later scan must not fail parity, and an answer that drops the time or the count must."""
    def reason(scanned, detail):
        return {"items": [{"reasons": [{"detail": detail, "meta": {"scanned_at": scanned}}]}]}

    file_answer = reason("2026-01-01 10:00 UTC", "As of 2026-01-01 10:00 UTC, 2 pages drift.")
    later = reason("2026-01-01 10:01 UTC", "As of 2026-01-01 10:01 UTC, 2 pages drift.")
    undated = reason("2026-01-01 10:01 UTC", "2 pages drift.")
    recounted = reason("2026-01-01 10:01 UTC", "As of 2026-01-01 10:01 UTC, 3 pages drift.")
    assert comparable(file_answer) == comparable(later)
    assert comparable(file_answer) != comparable(undated)
    assert comparable(file_answer) != comparable(recounted)


def prepare_sample(root, monkeypatch, request, sample):
    """Write the shared pages and the sample's own state; answer (command, arguments, schema)."""
    name = sample.split(":", 1)[0]
    sample_arguments = SAMPLES[sample]
    selector = (
        'paths: ["Notes/Secret Log.md", "Notes/Hidden/**"]'
        if name in PATH_POLICY_SAMPLES or sample in PATH_POLICY_SAMPLES else 'tags: ["secret"]'
    )
    restrict_external(root, selector)
    dated = sample in ("record_memory:query", "review_memory:plan-progress")
    if sample_arguments.get("validate_only") or name == "observe_memory" or dated:
        request.getfixturevalue("validation_clock")
    if sample == "maintain_memory:reconcile":
        # Reconcile verifies the receipt journal, which each call extends: keep it as prepared.
        monkeypatch.setattr(egress, "emit_boundary_receipt", lambda _collector: None)
    if sample == "maintain_memory:convert-originals":
        # Its preview refuses where the launcher cannot start a conversion; this sample proves its inventory read.
        from evermatter import artifact_lifecycle
        monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    if sample == "schema_memory:census":
        from evermatter import relation_census
        monkeypatch.setattr(relation_census, "_cohort_now", lambda: datetime(2026, 1, 1, tzinfo=UTC))
    if sample == "read_agenda":
        from evermatter import agenda_census
        monkeypatch.setattr(agenda_census, "_now", lambda: datetime(2026, 1, 1, tzinfo=UTC))
    if sample == "maintain_memory:fix":
        # The fix plan backfills a missing date with today, and its audit ages sources from today.
        # Both answers read one today, so a run that crosses midnight compares them.
        from evermatter import audit, audit_fix

        today = dt.date.today()

        class AnyDate(type):
            # The modules check values with isinstance; every real date stays an instance.
            def __instancecheck__(cls, value):
                return isinstance(value, dt.date)

        class PinnedDate(dt.date, metaclass=AnyDate):
            @classmethod
            def today(cls):
                return today

        for module in (audit, audit_fix):
            monkeypatch.setattr(module, "dt", SimpleNamespace(**{**vars(dt), "date": PinnedDate}))
    write_pages(root)
    write_pages(root, UNIT_PAGES)
    write_pages(root, {
        SOURCE: "---\ntitle: Beacon Survey\ntype: source\ncreated: 2025-01-01\n---\n"
        "# Beacon Survey\n\nThe lighthouse lantern uses oil.\n",
    })
    # Give the provenance reader a real observation to lose when a projection disappears.
    with (root / CLAIM).open("a") as page:
        page.write("\nA lantern observation. <!-- survey:beacon -->\n")
    if name == "episode_memory":
        record_episode(root)
    if sample == "observe_memory:validate":
        write_pages(root, {
            LANTERN_CARE: "---\ntitle: Lantern Care\ntype: insight\ntopics: [equipment]\n---\n# Lantern Care\n\n"
            "Notes on the lighthouse lantern.\n",
            LANTERN_RULE: "---\ntitle: Lantern Rule\ntype: insight\ntopics: [equipment]\n---\n# Lantern Rule\n\n"
            f"## Observations\n\n- [decision] {LANTERN_RULE_LINE} ^dusk\n",
        })
    if sample == "maintain_memory:tag-variants":
        write_pages(root, {
            f"Knowledge Base/Notes/Tag-{number}.md":
                f"---\ntitle: Tag {number}\ntags: [{tag}]\n---\n# Tag\n"
            for number, tag in enumerate(("harbors", "harbor", "harbor"))
        })
    build_indexes(root)
    if sample == "observe_memory:validate":
        # The candidates come from the catalogue's indexes, which a service's first fold leaves built.
        built_catalogue(root).close()
    source_schema = schema.load_source_schema(root)
    arguments = copy.deepcopy(sample_arguments)
    if arguments.get("ref") == "$review":
        items = attention.attention(
            root, categories=["unprocessed_source"], limit=0, record_surfacing=False,
        ).items
        arguments["ref"] = next(item.ref for item in items if item.path == SOURCE)
    if arguments.get("ref") == "$advisory":
        # A published advisory result names the claim page and that page's fingerprint.
        receipt, _fingerprint = prepare_advisory_custody(root, batch_id="b-surface", target_rel=CLAIM)
        arguments["ref"] = derived_receipts.advisory_result_ref(root, receipt)
    if arguments.get("unit_ref") == "$oil":
        # The lamp claim's stable name, as a caller that read the page would send it.
        arguments["unit_ref"] = context_refs.vault_ref(LAMP) + "#oil"
    if arguments.get("expected_hash") == "$hash":
        # A guarded supersede binds to the version that the shared pages wrote above.
        arguments["expected_hash"] = hashlib.sha256((root / arguments["path"]).read_bytes()).hexdigest()
    if arguments.get("expected_fingerprint") == "$fingerprint":
        # The version of the claim that the caller read.
        page = (root / LAMP).read_text(encoding="utf-8")
        units = semantic_contract.build_page_state(root, LAMP, page).document.units
        arguments["expected_fingerprint"] = next(unit.fingerprint for unit in units if unit.anchor == "oil")
    command = READ_INVOCATIONS[sample]
    assert commands.invocation_is_read_only(command, arguments)
    return command, arguments, source_schema


#: The violation of a read that reads a protected table of the store outside a governed or trusted view (D9,
#: `store_guard`).
PROTECTED_READ = "protected read outside a governed or trusted view"

#: Each call into file mode's freshness registry that a store-mode read makes on purpose, keyed by the
#: called function and the source module and function that call it, with why it reads no stored page's
#: disk state as truth (3.2). Every other call, and every repair request, is a violation.
STORE_WITNESSES_ACCEPTED: dict[tuple[str, str], str] = {
    ("signature_from_stat", "working_set_index.py _page_key"):
        "keys a file that the store does not own on its stat, as D1 keeps such a file disk-canonical",
    ("stat_signature", "context_catalogue.py _fold_path"):
        "stats only a file that the store serves no row for, such as a collection layer's manifest; "
        "the catalogue signature also carries the manifest's own version",
    ("is_live", "working_set_heat.py fold_external"):
        "folds the heat of files that the store does not own, as D1 keeps such files disk-canonical; "
        "the store's own pages fold from its audit trail",
    ("delta_since", "working_set_heat.py fold_external"):
        "folds the heat of files that the store does not own, as D1 keeps such files disk-canonical; "
        "the store's own pages fold from its audit trail",
}

#: The violation of a store-mode read that consults the freshness registry or asks for a repair.
FRESHNESS_WITNESS = "file-mode freshness witness or repair"


def unaccepted_witnesses(events):
    """The registry calls on a request thread and the repair requests that no entry above accepts."""
    calls = [
        (name, where) for name, where, thread in events["witnesses"] if thread in events["request_threads"]
    ]
    calls += [(name, where) for name, where, _thread in events["repairs"]]
    return [
        f"{name} from {where}" for name, where in calls
        if (name, f"{where.split(':', 1)[0]} {where.rsplit(' ', 1)[-1]}") not in STORE_WITNESSES_ACCEPTED
    ]


def store_read_violations(events):
    violations = []
    if events["page_io"]:
        violations.append("page filesystem read")
    if events["sidecars"]:
        violations.append("sidecar connection")
    if len(events["snapshots"]) != 1:
        violations.append(f"snapshots={len(events['snapshots'])}")
    if set(events["snapshot_threads"]) != set(events["request_threads"]):
        violations.append("off-thread snapshot")
    if events["machinery"]:
        violations.append("file-mode machinery")
    if events["checkpoints"]:
        violations.append("file-mode graph checkpoint read")
    if events["protected_reads"]:
        violations.append(PROTECTED_READ)
    if unaccepted_witnesses(events):
        violations.append(FRESHNESS_WITNESS)
    return violations


#: Each registered read that still breaks the store-mode read contract, why, and the only violations
#: it may show. Its marker is strict, so a fix that makes the read pass fails here until its entry
#: goes, and any other violation fails it as a regression.
STORE_READ_GAPS: dict[str, tuple[str, frozenset[str]]] = {}


@pytest.mark.parametrize("sample", [
    pytest.param(key, marks=pytest.mark.xfail(
        strict=True, raises=ReadSurfaceViolation, reason=STORE_READ_GAPS[key][0]
    )) if key in STORE_READ_GAPS else key
    for key in sorted(READ_INVOCATIONS)
])
def test_each_registered_read_uses_the_store(vault, monkeypatch, record_property, request, sample):  # noqa: F811
    """Lost content, changed refusals, projection I/O, sidecars, extra snapshots and repairs."""
    assert sample in SAMPLES, f"registered read invocation {sample} has no sample"
    name = sample.split(":", 1)[0]
    sample_arguments = SAMPLES[sample]
    command, arguments, source_schema = prepare_sample(vault, monkeypatch, request, sample)
    # A busy test machine must not end the look for earlier choices in one of the two answers only.
    monkeypatch.setattr(supersession_candidates, "MAX_SECONDS", 30.0)
    links = bool(sample_arguments.get("links") or sample in ("list_inbound_links", "connect_memory:inbound-links"))
    callers = {"owner": nullcontext, "external": lambda: request_scope(EXTERNAL)}
    before = {}
    for caller, scope in callers.items():
        clear_reader_caches(vault)
        # Cache eviction also clears the watcher registry. Restore service readiness before
        # comparing bounded graph reads and complete link answers with the store's current rows.
        if sample_arguments.get("links") or name in {"viewer_map", "review_memory"}:
            freshness.seed(vault, "vault", (
                (str(path), freshness.stat_signature(path)) for path in vaults.walk_vault_md(vault)
            ))
            if name == "review_memory":
                # Compare full annotations with the store's current structures, not a stale file catalogue.
                assert lexstore.ensure_fresh(vault)
            assert epistemic_graph.EpistemicGraphIndex(vault).available()
        if name == "bootstrap":
            # Its vocabulary section counts pages from the catalogue at the live Knowledge Base
            # checkpoint, which a service seeds; the store counts its own rows at its revision.
            kb = vaults.kb_root(vault)
            freshness.seed(vault, "kb", ((str(path), freshness.stat_signature(path)) for path in find._walk_md(kb)))
            assert lexstore.ensure_fresh(vault)
        if sample_arguments.get("links"):
            assert vaults.prime_inbound_index(vault, eager=True)
        with scope():
            before[caller] = comparable(
                answer(command, vault, arguments, source_schema), inbound_links=links, graph_root=vault,
            )
    # Exactly the listed samples refuse the owner, so the list counts the samples that prove only
    # an equal refusal.
    assert ("refusal" in before["owner"]) is (sample in OWNER_REFUSALS), f"file-mode sample: {before['owner']}"
    if sample in OWNER_REFUSALS:
        assert before["owner"]["reason"].startswith(OWNER_REFUSALS[sample])
    if sample == "observe_memory:validate":
        # The store answer must then list it too, read from the request's one snapshot.
        assert [item["line"] for item in before["owner"]["possible_supersedes"]] == [LANTERN_RULE_LINE]

    owned = {
        item.rel: (vault / item.rel).read_bytes()
        for item in ownership.iter_owned(vault)
        if item.ownership is ownership.Ownership.PAGE
    }
    # Settle repair started by the file-mode baselines before switching modes.
    # The process-wide audit must still catch repair started after migration.
    assert lexstore.await_repairs_idle(vault), "file-mode baseline repair did not settle"
    assert migrate_apply(vault) == 0
    if name == "coordination_status" or sample == "maintain_memory:collections-store-adopt-local":
        # Migration takes a lease and changes contention counters, and it publishes a new vault
        # replica that adopt-local previews. Observe the same operational state through file
        # mode before comparing backend-specific diagnostics.
        with monkeypatch.context() as file_mode:
            file_mode.setattr(mode, "store_mode_for_reads", lambda _root: False)
            for caller, scope in callers.items():
                with scope():
                    before[caller] = comparable(answer(command, vault, arguments, source_schema), inbound_links=links)
    expected = copy.deepcopy(before)
    # These store-mode refusals are named in the governance-kernel delta. The owner and every other response
    # still use the file-mode baseline, and all samples must pass the same store access checks.
    if sample in ("govern_memory:explain", "govern_memory:simulate"):
        expected["external"] = {"refusal": "GovernanceError", "reason": "INVALID_INSPECTION_PATH: path must be canonical"}
    elif sample in (
        "maintain_memory:fix",
        "maintain_memory:backfill-ids",
        "maintain_memory:rewrite-identity",
        "maintain_memory:rollback-identity",
    ):
        expected["external"] = {"available": False, "reason": "audience_restricted"}
    elif sample == "adopt_vault:scan-only":
        expected["external"]["semantic_census"] = {"available": False, "reason": "audience_restricted"}
    if sample in ("overview", "adopt_vault:scan-only"):
        external = expected["external"]
        structure = external if sample == "overview" else external["overview"]
        # This fixture fits in the whole file-mode tree. Its displayed rows give
        # the folders with admitted files, without counting empty directories.
        assert all(row["children_omitted"] == 0 for row in structure["tree"])
        shown = [row for row in structure["tree"] if row["files_recursive"]]
        structure["skipped"]["dirs"] = []
        structure["totals"]["dirs"] = sum(bool(row["path"]) for row in shown)
        structure["totals"]["max_depth_seen"] = max((row["depth"] for row in shown), default=0)
        if sample == "adopt_vault:scan-only":
            external["summary"]["totals"] = copy.deepcopy(structure["totals"])
    if sample in STORE_ONLY:
        for caller, scope in callers.items():
            clear_reader_caches(vault)
            with scope():
                expected[caller] = comparable(answer(command, vault, arguments, source_schema), inbound_links=links)
        assert expected["owner"]["mutated"] is False and expected["owner"]["pages"], expected["owner"]
    if sample == "remove_source":
        # Each caller is refused in both modes. The owner's refusal in store mode names the web address that is missing.
        expected["owner"]["reason"] = (
            "SOURCE_REMOVAL_UNAVAILABLE: Nothing was removed: this service has no web address for its confirmation page.")
    if sample == "observe_memory:supersede":
        # The store preview binds a stored relationship to its transition token.
        for caller, scope in callers.items():
            clear_reader_caches(vault)
            with scope():
                value = comparable(
                    answer(command, vault, arguments, source_schema), inbound_links=links,
                    prospective_relationships=caller == "owner",
                )
            if caller == "owner":
                assert value["mutated"] is False
                for field in ("operation", "path", "before_hash"):
                    assert value[field] == before[caller][field]
            else:
                assert value == before[caller]
            expected[caller] = value
    if name == "coordination_status":
        # Sidecar synchronization does not exist in store mode; assert the canonical revision instead.
        with read.snapshot(vault) as snapshot:
            revision = snapshot.revision
        for value in expected.values():
            value["graph_sync"] = {"state": "current", "generation": None}
            # Store mode also reports this process's listing cache, and a test process takes none (design D4).
            no_cache = comparable({"vault_store": {"listing_cache": listing_cache.status(vault, None)}})
            value["vault_store"] = {"state": "available", "revision": revision, **no_cache["vault_store"]}
    if sample == "schema_memory:census":
        # Canonical-vault-store graph reads identify the store revision, not the sidecar counter.
        with read.snapshot(vault) as snapshot:
            revision = snapshot.revision
        for value in expected.values():
            if value.get("graph_generation") is not None:
                value["graph_generation"] = revision
    if sample == "maintain_memory:collections-store":
        # A store-mode preview adds the served import's state, empty here, and names the service route, not the CLI it refuses.
        owner = expected["owner"]
        file_route = "ask the running service, or run `evermatter collections migrate --dry-run` on the host"
        assert file_route in owner["outcome"], owner
        owner["outcome"] = owner["outcome"].replace(
            file_route, f"call `inspect_memory` with operation `{IMPORT_OPERATION}` on the running service")
        owner.update(plan_id=None, pending_import=None, import_gaps=[])
    if sample == "review_memory:held":
        # Only a store-mode vault keeps a held queue; file mode answers that it has none.
        for value in expected.values():
            value["outcome"] = "Nothing is held: no outside edit or delete waits for a choice."
    if name == "viewer_map":
        with read.snapshot(vault) as snapshot:
            revision = snapshot.revision
        for value in expected.values():
            # The static graph identity survives migration; volatile file witnesses do not.
            value["snapshot"].pop("recall_projection_identity")
            value["snapshot"]["generation"] = str(revision)
    for sidecar in (epistemic_graph.sidecar_path(vault), lexstore.lexical_path(vault)):
        sidecar.unlink(missing_ok=True)
        sidecar.write_bytes(SENTINEL)

    if sample == "maintain_memory:tag-variants":
        # Tags remain canonical store facts when ordinary lexical retrieval uses its Python rung.
        monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")
    observations = []
    for damage in ("deleted", "poisoned"):
        for relative in owned:
            path = vault / relative
            if damage == "deleted":
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(SENTINEL)
        for caller, scope in callers.items():
            clear_reader_caches(vault)
            # Only migrated page rows count: a prospective destination or schema folder is no stored projection.
            with scope():
                with record_store_reads(vault, monkeypatch, page_paths=owned) as events:
                    raw = answer(command, vault, arguments, source_schema, store=True)
                actual = comparable(
                    raw, inbound_links=links, graph_root=vault,
                    prospective_relationships=sample == "observe_memory:supersede" and caller == "owner",
                )
            violations = store_read_violations(events)
            if actual != expected[caller]:
                violations.insert(0, "answer differs")
            observations.append({
                "caller": caller, "damage": damage, "violations": violations,
                "events": events, "file_answer": before[caller], "expected_answer": expected[caller],
                "store_answer": actual,
            })
    record_property("read_surface", json.dumps(observations, default=str))
    failures = [row for row in observations if row["violations"]]
    tolerated = STORE_READ_GAPS[sample][1] if sample in STORE_READ_GAPS else frozenset()
    if any(not set(row["violations"]) <= tolerated for row in failures):
        # Not the known gap: a plain assertion, which the strict marker does not take as expected.
        raise AssertionError(json.dumps(failures, indent=2, default=str))
    if failures:
        raise ReadSurfaceViolation(json.dumps(failures, indent=2, default=str))

"""The ``state.search`` part of the read engine's frame: what a search reads of the worker's vocabularies.

The engine holds no word list, type, status or relation of its own. Each value here comes from the function or
constant that the worker's own search uses, so the two cannot drift apart; ``native/read-engine/src/search/mod.rs``
names what it does with each. The overlay files that shaped the values go with them by digest, and the engine
refuses when its snapshot of the store holds other bytes.
"""

from __future__ import annotations

import calendar
import dataclasses
import datetime
import functools
import importlib.metadata
import importlib.util
import inspect
import json
import os
import types
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: How often the vocabularies are read again when an overlay changed under the read.
_ATTEMPTS = 3


class OverlayMoved(RuntimeError):
    """An overlay kept changing while its vocabulary was read, so no digest names what was read."""


def _overlays(root: Path) -> list[dict[str, str | None]]:
    """Each selected vocabulary overlay with the digest of its stored bytes, or None when the vault has none."""
    from . import (
        category_ties,
        entity_types,
        lifecycle_statuses,
        note_types,
        relation_registry,
        semantic_language_registry,
    )
    from .vault_store import read as store_read
    from .vocabulary import instances

    paths = sorted({
        instances.selected_overlay(root, spec)
        for spec in (
            note_types.SPEC, lifecycle_statuses.SPEC, relation_registry.SPEC, entity_types.SPEC,
            semantic_language_registry.CATEGORY_SPEC, category_ties.SPEC,
        )
    })
    # One read of the store for all of them: a search pays for this each time.
    if not all(store_read.serves_many(root, paths).values()):
        raise OverlayMoved("a vocabulary overlay is held outside the store")
    with store_read.snapshot(root) as view:
        metas = view.page_metas(paths)
    return [{"path": path, "sha256": metas[path].sha256 if path in metas else None} for path in paths]


def _statuses(root: Path) -> dict[str, Any]:
    """The lifecycle class of every spelling of a status, as `lifecycle_statuses` compares them."""
    from . import lifecycle_statuses
    from .vocabulary import registry

    basis = lifecycle_statuses.Basis(root)
    spellings = {
        spelling
        for entry in registry.load(lifecycle_statuses.SPEC, root).entries.values()
        for spelling in (entry.key, entry.label, *entry.aliases)
    }
    return {registry.token(spelling): basis.classify(spelling) for spelling in sorted(spellings)}


def _referents(root: Path, statuses: dict[str, Any]) -> dict[str, Any]:
    """What asks for a person or a thing, and what makes a page one (`referent_resolution`, `entity_registry`)."""
    from . import (
        entity_registry,
        entity_types,
        lifecycle_statuses,
        note_types,
        referent_resolution,
        referent_runtime,
    )

    registry = entity_types.load_entity_types(root)
    # All the spellings in one are a label that no registry has.
    unregistered = lifecycle_statuses.Basis(root).classify("-".join(statuses))
    return {
        "enabled": referent_runtime.enabled(),
        "nouns": referent_resolution.cue_nouns_for(registry),
        "interrogative": sorted(referent_resolution._INTERROGATIVE_NOUNS),  # noqa: SLF001
        "counts": referent_resolution._COUNT_WORDS,  # noqa: SLF001
        "stops": sorted(referent_resolution._STOP_WORDS),  # noqa: SLF001
        "folder": entity_types.ENTITIES_FOLDER,
        "hubs": sorted(note_types.entity_hub_keys()),
        "types": {
            definition.id: {
                "folder": definition.folder,
                "family": registry.family_of(definition.id) or definition.id,
                "fields": entity_registry.attribute_fields(definition),
            }
            for definition in registry.active_definitions
        },
        "aliases": {alias: definition.id for alias, definition in registry.by_alias.items()},
        "statuses": {token: status.carryable for token, status in statuses.items()},
        "unregistered": unregistered.carryable if unregistered.lifecycle_class else None,
        "anchors": referent_runtime._REFERENT_ANCHOR_CAP,  # noqa: SLF001
        "most": referent_resolution.REFERENT_CANDIDATE_CAP,
    }


def _units(root: Path) -> dict[str, Any]:
    """Which headings open a unit, and how long a unit with an end date holds (`semantic_units`, `date_precision`)."""
    from . import date_precision, semantic_blocks, semantic_language_registry, semantic_units

    language = semantic_language_registry.load_registry(root)
    known = {
        *semantic_language_registry._core_heading_aliases(),  # noqa: SLF001
        *language.core_kinds, *language.kinds, *language.heading_aliases, *language._kind_labels()[1],  # noqa: SLF001
    }
    kinds = {
        heading: semantic_blocks._resolve_block_type(  # noqa: SLF001
            heading, resolver=lambda title: language.resolve_heading(title).resolved,
        )[0]
        for heading in sorted(known)
    }
    return {
        "format": semantic_units.STRUCTURAL_FORMAT,
        "headings": {heading: kind for heading, kind in kinds.items() if kind is not None},
        "scoped": [heading for heading in kinds if language.resolve_heading(heading).status == "scope_violation"],
        "title_level": semantic_blocks._TITLE_HEADING_LEVEL,  # noqa: SLF001
        "precisions": {
            key: {"grain": item.grain, "bound": item.bound, "applies_to": sorted(item.applies_to)}
            for key, item in date_precision.precisions().items()
        },
        "precision": date_precision.default().key,
    }


def _vocabulary(root: Path) -> dict[str, Any]:
    from . import (
        epistemic_graph,
        find,
        find_policy,
        media_engines,
        note_types,
        ranking_config,
        relation_registry,
        working_set_index,
    )

    ranking = find._active_ranking()  # noqa: SLF001
    basis = note_types.Basis(root)
    relations = relation_registry.load_registry(root)
    statuses = _statuses(root)
    fields = {field.name: getattr(ranking, field.name) for field in dataclasses.fields(ranking)}
    return {
        "function_stems": sorted(find_policy._function_word_stems()),  # noqa: SLF001
        "question_stops": sorted(working_set_index.STOPWORDS),
        "referents": _referents(root, statuses),
        "policy": {
            "temporal": find_policy.TEMPORAL_MARKERS.pattern,
            "relationship": find_policy.RELATIONSHIP_MARKERS.pattern,
            "type_factors": {
                key: find_policy.type_multiplier(key, ranking, basis) for key in basis.keys(lambda _type: True)
            },
            "superseded": [token for token, status in statuses.items() if status.require() == "superseded"],
        },
        "ranking": {
            name: fields[name]
            for name in (  # nosemgrep: ep-word-set -- the knobs the engine's ranking reads, by field name
                "rrf_k", "compiled_boost", "source_penalty", "superseded_penalty", "candidate_multiplier",
                "candidate_floor", "graph_seed_cap", "temporal_boost", "clip_semantic_alpha",
                "clip_semantic_min_population", "clip_media_restricted_weight",
            )
        } | {
            "lanes": list(ranking_config.LANE_ORDER),
        } | {
            f"weights_{intent}": list(fields[f"intent_weights_{intent}"])
            for intent in ("conceptual", "exact", "relationship", "temporal")
        },
        "graph": {
            "enabled": epistemic_graph.graph_enabled(),
            "derived_origins": sorted(relation_registry.DERIVED_ORIGINS),
            "candidate": epistemic_graph.CANDIDATE_STATUS,
            "relations": {
                key: {
                    "label": relation_registry.display_label(relations, key),
                    "plain": relations.has(key, "plain_link"),
                }
                for key in (*relations.core, *relations.extensions)
            },
            "aliases": dict(relations.aliases),
            "core": sorted(relations.core),
            "core_prefix": relation_registry.CORE_PREFIX,
        },
        "units": _units(root),
        "recordings": {
            "fields": list(epistemic_graph.source_fields()),
            "kinds": sorted(media_engines.SPEECH_KINDS),
            "notes": sorted(basis.keys(note_types.ranks_as_compiled)),
            "alpha": float(fields["working_set_semantic_alpha"]),
            "least_rows": int(fields["working_set_semantic_min_population"]),
        },
        "quoted": sorted(basis.keys(note_types.raw)),
        "captured": sorted(basis.keys(note_types.captured_source)),
        "category_counts": _category_counts(root),
    }


def _category_counts(root: Path) -> dict[str, Any]:
    """The names of the category registry, and the replies to a request for the numbers of the categories that need no
    count. Python words its refusals before it reads a page."""
    from . import category_counts, cli_ops, commands, semantic_language_registry, structured_filters
    from .vocabulary import registry

    def refused(refuse: Callable[..., object], *arguments: Any, **options: Any) -> dict[str, Any]:
        try:
            refuse(*arguments, **options)
        except (cli_ops.OpError, ValueError) as error:
            return _refused(error)
        raise AssertionError(f"nothing refuses {options or arguments}")

    many = category_counts.POOL_CAP + 1
    too_many = refused(commands._category_list_pool, root, [f"zzzz {name}" for name in range(many)], "kb")  # noqa: SLF001
    return {
        "registered": sorted(registry.load(semantic_language_registry.CATEGORY_SPEC, root).entries),
        "not_countable": commands._CATEGORY_LIST_NOT_COUNTABLE,  # noqa: SLF001
        "widen_line": category_counts.WIDEN_LINE,
        "limits": {
            name.lower(): getattr(category_counts, name)
            for name in (  # nosemgrep: ep-word-set -- the limits that the engine reads, by constant name
                "POOL_CAP", "MAX_NEAR", "MOST_USED", "SHARED_PART_CHARS", "ONE_EDIT_CHARS",
            )
        },
        "refused": {
            "widens_nothing": refused(commands.op_ask_memory, root, widen_categories=True),
            "widens_passages": refused(
                commands.op_ask_memory, root, widen_categories=True, categories=["zzzz"], result_level="passage"),
            "widens_list": refused(
                commands.op_ask_memory, root, widen_categories=True, categories=["zzzz"], list_categories=True),
            "query": refused(commands._refuse_category_list, "zzzz", None),  # noqa: SLF001
            "more": refused(commands._refuse_category_list, "", "zzzz"),  # noqa: SLF001
            "too_many": {"code": too_many["code"], "message": too_many["message"].split(str(many))},
            "nameless": refused(commands._category_list_pool, root, [""], "kb"),  # noqa: SLF001
            "invalid": refused(
                structured_filters.compile_filter, None, shortcuts=structured_filters.FilterShortcuts(categories=("7",))),
        },
    }


def _listing(root: Path) -> dict[str, Any]:
    """How a complete list of units is cut, and what its categories and kinds mean (`unit_listing`,
    `semantic_language_registry.unit_query_plan`). A label that no map names stands for itself."""
    from . import (
        category_counts,
        find,
        semantic_kinds,
        semantic_labels,
        semantic_language_registry,
        semantic_units,
        structured_filters,
        unit_listing,
    )
    from .vault_store import rederive

    language = semantic_language_registry.load_registry(root)
    core_headings = semantic_language_registry._core_heading_aliases()  # noqa: SLF001
    named = language._kind_labels()[1]  # noqa: SLF001
    categories = {
        label: language.resolve_category(label)
        for label in sorted({
            *language.core_categories, *language.core_category_aliases, *language.categories, *language.category_aliases,
        })
    }
    kinds = {
        label: language.resolve_kind(label)
        for label in sorted({*language.core_kinds, *core_headings, *language.kinds, *language.kind_aliases, *named})
    }

    def spelled(spell: Callable[..., set[str]], keys: set[str]) -> dict[str, list[str]]:
        found = {key: sorted(spell(language, frozenset({key}))) for key in sorted(keys)}
        return {key: labels for key, labels in found.items() if labels != [key]}

    return {
        "page_cap": unit_listing.PAGE_CAP,
        "widened_whole": unit_listing.WIDENED_WHOLE_MAX,
        "undated": unit_listing.UNDATED,
        "short_total": category_counts.SHORT_TOTAL,
        "limit_pass": rederive.CATEGORY_LIMIT_PASS,
        "excerpt": find._UNIT_EXCERPT_MAX,  # noqa: SLF001
        "compact_kind": semantic_kinds.compact_kind(),
        "invalid": language._has_error_findings(),  # noqa: SLF001
        # Under its own name a category of some projects means the same on every page. An alias of it does not.
        "scoped": [
            label for label, found in categories.items()
            if found.status == "scope_violation" and language.category_aliases.get(label, label) != label
        ],
        "categories": {label: found.resolved or found.key for label, found in categories.items()},
        "kinds": {label: found.resolved or found.key for label, found in kinds.items()},
        "category_labels": spelled(
            semantic_language_registry._category_labels,  # noqa: SLF001
            {*language.core_categories, *language.categories,
             *language.core_category_aliases.values(), *language.category_aliases.values()},
        ),
        "heading_labels": spelled(
            semantic_language_registry._heading_labels,  # noqa: SLF001
            {*language.core_kinds, *core_headings.values(), *language.kinds, *language.heading_aliases.values(),
             *named.values()},
        ),
        "verdicts": dict(language._labels(semantic_labels.VERDICTS)[1]),  # noqa: SLF001
        "most_values": structured_filters.MAX_LIST_VALUES,
        "most_chars": semantic_units.CATEGORY_MAX_CHARS,
        "ties": _category_ties(root),
    }


def _category_ties(root: Path) -> dict[str, Any]:
    """The accepted ties between the vault's categories, by the tie kinds that code follows, and what a search says that
    adds none (`category_ties.expand_categories`)."""
    from . import category_ties, commands, unit_listing
    from .vocabulary import registry

    kinds = category_ties._kinds()  # noqa: SLF001
    resolve = category_ties._resolver(root)  # noqa: SLF001
    try:
        entries = registry.load(category_ties.SPEC, root).entries
    except Exception:  # noqa: BLE001 - only the searches that follow ties then go to Python
        followed = None
    else:
        accepted = category_ties._active_ties(entries, include_proposed=False)  # noqa: SLF001
        ties = sorted(accepted, key=lambda tie: tie.key)
        followed = [
            {
                "label": found.label,
                "directed": found.attributes["direction"] == category_ties.DIRECTED,
                "ties": [[resolve(tie.source), resolve(tie.target)] for tie in ties if tie.kind == kind],
            }
            for kind, found in sorted(kinds.items())
        ]
    ranked = commands._unwidened_reason("zzzz", "hybrid", "auto", None, None, None, None)  # noqa: SLF001
    said = "Related categories were not added because {}."
    return {
        "kinds": followed,
        "ranked": said.format(ranked),
        "too_long": said.format(unit_listing.WidenedListTooLong.reason()),
        "most_categories": category_ties.MAX_CATEGORIES,
    }


#: Each vault's vocabulary and the part of it that a list of units reads, with the basis that both were read from.
#: Reading the registries costs far more than a search.
_KEPT: dict[Path, tuple[tuple[Any, ...], tuple[dict[str, Any], dict[str, Any]]]] = {}


def _kept_vocabulary(root: Path) -> tuple[list[dict[str, str | None]], tuple[dict[str, Any], dict[str, Any]]]:
    """The overlays of the vault and what they say, read again only when an overlay's bytes or a setting changed."""
    from . import epistemic_graph, find, referent_runtime

    for _attempt in range(_ATTEMPTS):
        overlays = _overlays(root)
        basis = (overlays, find._active_ranking(), epistemic_graph.graph_enabled(), referent_runtime.enabled())  # noqa: SLF001
        kept = _KEPT.get(root)
        if kept is not None and kept[0] == basis:
            return overlays, kept[1]
        vocabulary = _vocabulary(root), _listing(root)
        if overlays == _overlays(root):
            _KEPT[root] = (basis, vocabulary)
            return overlays, vocabulary
    raise OverlayMoved("a vocabulary overlay changed during each read")


@functools.lru_cache(maxsize=2)
def _encoder_files(model: str, artifact: str, _written: tuple[int, int]) -> tuple[dict[str, Any], str] | None:
    """What the engine opens to encode as ``model``'s ONNX encoder does, and the fingerprint of its vectors.

    Kept until the artefact's manifest is written again. None when the engine cannot compute the same vector.
    """
    from . import embedding_backend

    served = embedding_backend.served_artifact(model)
    manifest = embedding_backend._read_manifest(Path(artifact))  # noqa: SLF001
    expected = embedding_backend._artifact_identity(model, served)  # noqa: SLF001
    library = _runtime_library()
    if library is None or any(manifest.get(key) != value for key, value in expected.items()):
        return None
    profile = dataclasses.replace(embedding_backend.read_profile(model), artifact_digest=manifest.get("digest"))
    # The engine takes the first token's state for the text's, and encodes one text at a time.
    if profile.pooling != "cls" or profile.quantization != embedding_backend.ORT_DYNAMIC_INT8:
        return None
    settings = {
        "library": library,
        "artifact": artifact,
        "files": list(served.files),
        "digest": profile.artifact_digest,
        "tokenizer": embedding_backend.require_tokenizer(model),
        "max_tokens": profile.max_seq,
        "query_prefix": profile.query_prefix,
        "collapse_whitespace": profile.collapse_whitespace,
        "output": None,
        "quiet": False,
    }
    return settings, profile.fingerprint()


def _runtime_library() -> str | None:
    """The ONNX Runtime that this process encodes with, when its wheel holds exactly one."""
    runtime = importlib.util.find_spec("onnxruntime")
    libraries = sorted(Path(runtime.origin).parent.glob("capi/libonnxruntime.so*")) if runtime else []
    return str(libraries[0]) if len(libraries) == 1 else None


def _session(configure: Callable[..., None], default_threads: int) -> dict[str, Any]:
    """What a session of this process runs with, as `configure` sets it."""
    from . import runtime_resources

    options = types.SimpleNamespace(add_session_config_entry=lambda *_entry: None)
    configure(options, default_threads=default_threads)
    return {
        "threads": options.intra_op_num_threads,
        "share_weights": runtime_resources.onnx_share_weights_enabled(),
    }


def _images(root: Path) -> dict[str, Any]:
    """The sidecar of the pictures' vectors, and the encoder that puts a query among them."""
    from . import clip_query, embedding_backend, index_paths, media_models, runtime_resources

    spec = media_models.model_spec("image-query")
    served = media_models.artifact_spec(spec)
    folder = embedding_backend.artifact_dir(spec["model"], served)
    library = _runtime_library()
    encoder = {
        "library": library,
        "artifact": str(folder),
        # The graph is the first of the artefact's files.
        "files": list(served.files),
        "digest": served.digest[:16],
        "tokenizer": str(folder / spec["tokenizer_file"]),
        "max_tokens": spec["max_tokens"],
        "query_prefix": "",
        "collapse_whitespace": False,
        "output": spec["output_name"],
        "quiet": True,
        **_session(runtime_resources.configure_onnx_media_session_options, clip_query.DEFAULT_THREADS),
    }
    return {
        "encoder": encoder if library and served.files[0] == spec["graph_file"] else None,
        "file": index_paths.clip_sidecar_path(root).name,
    }


#: The stored vectors that a filtered search reads before it reads the rest. Without a limit, a filter that most pages
#: pass would read a vector of every page.
FIRST_ROWS = 1000


def _vectors(root: Path) -> dict[str, Any] | None:
    """The encoder and the vector sidecar that a search ranks by, or None when only the worker can use them."""
    from . import (
        cloud_cell,
        embedding_backend,
        embedding_index,
        embeddings,
        index_paths,
        picture_terms,
        recall_migration,
        recall_space,
        runtime_resources,
    )
    from .vault_store import vector_coverage

    model = embeddings.MODEL_NAME
    served = embedding_backend.served_artifact(model)
    if (
        served is None
        or cloud_cell.resource_policy() == "service-v1"
        or recall_migration.building_sidecar(root) is not None
    ):
        return None
    artifact = embedding_backend.artifact_dir(model, served)
    try:
        written = (artifact / embedding_backend._ARTIFACT_MANIFEST).stat()  # noqa: SLF001
    except OSError:
        return None
    files = _encoder_files(model, str(artifact), (written.st_ino, written.st_mtime_ns))
    if files is None:
        return None
    settings, fingerprint = files
    return {
        "encoder": settings | _session(
            runtime_resources.configure_onnx_session_options, embedding_backend.SERVED_DEFAULT_THREADS
        ),
        "sidecar": {
            "file": index_paths.sidecar_path(root).name,
            "model": [recall_space.META_MODEL, model],
            "fingerprint": [recall_space.META_FINGERPRINT, fingerprint],
            "dim": recall_space.META_DIM,
            "seen": [embedding_index.STORE_CURSOR_REVISION, embedding_index.STORE_CURSOR_SEQ],
            "terms": [embedding_index.STORE_PICTURE_TERMS, picture_terms.PICTURE_TERMS_VERSION],
            "picture_basis": embedding_index.stamp_basis("", picture_terms.PICTURE_TERMS_VERSION),
            "picture_kind": picture_terms.PICTURE_KIND,
            "skipped": sorted(index_paths.SKIP_MARKDOWN_NAMES),
            "failed_attempts": vector_coverage.FAILED_ATTEMPTS,
        },
        # A search then says that its results may miss pages. A recall ranks by the same vectors and says nothing.
        "unchecked": recall_migration.coverage_unchecked(root),
        "first_rows": FIRST_ROWS,
    }


#: Frontmatter keys whose presence makes a hit's text, title, passage or label come from a rule that the engine's
#: search does not have. The engine's port boundary, not vocabulary: a hit whose page names one is refused.
UNPORTED_KEYS = (  # nosemgrep: ep-word-set -- the port's own closed refusal set, see above
    "artifact_path", "declared_passages",
)


#: Stands for the file in the step that shows a hit's file.
_FILE_PLACE = "\x00"
#: Stands for the moment that matched in a recording. No other number of a step is as large as its seconds.
_MOMENT_PLACE = "999:59:59"


@functools.lru_cache(maxsize=8)
def _moves(_surface: Any) -> dict[str, Any]:
    """The next step of a search without a hit, the one that shows a file, by each kind that the surface reads, and
    the lines that name the call for a dataset's rows.

    A step is a JSON text, because the order of its fields is part of the reply. The bound surface spells its tools.
    """
    from . import capabilities, commands, dataset_values, read_next_action, source_inspection

    reads_rows = capabilities.active_call_text("query_dataset", {"path": _FILE_PLACE})
    lines = {"cut": source_inspection.value_truncation_line(reads_rows), "next": dataset_values.next_action_line(reads_rows)}
    kinds = {
        variant.action
        for command in commands.PRODUCT_COMMANDS
        if command.name == "read_media"
        for rendering in command.renderings
        for variant in rendering.variants
    }

    def views(**moment: str) -> dict[str, str]:
        shown = {
            kind: read_next_action.move({"hits": [{"media_type": kind, "media_file": _FILE_PLACE, **moment}]}, search=True)
            for kind in sorted(kinds)
        }
        return {kind: json.dumps(view) for kind, view in shown.items() if view is not None}

    whole, timed = views(), views(transcript_match_at=_MOMENT_PLACE)
    return {
        "miss": json.dumps(read_next_action.move({"hits": []}, search=True)),
        "views": whole,
        "moments": {kind: view for kind, view in timed.items() if view != whole.get(kind)},
        "place": _FILE_PLACE,
        "window": list((read_next_action.moment_window({"transcript_match_at": _MOMENT_PLACE}) or {}).values()),
        # Around the path of the dataset, which each line quotes.
        "rows": {name: line.split(repr(_FILE_PLACE)) for name, line in lines.items()},
    }


#: What decides a ranking and so goes into the digest that a `more` value carries, by the argument's own name
#: (`listing_request` in `commands.op_find`, and what `ranked_paging.request_digest` is given beside it there).
_DIGESTED = (  # nosemgrep: ep-word-set -- parameter names of `op_find`, which builds the digest from a literal
    "query", "types", "projects", "tags", "speakers", "file_types", "exclude_file_types", "categories", "kinds",
    "source_kinds", "domains", "relations", "relation_of", "relation_direction", "filters", "people", "result_level",
    "limit", "scope", "mode", "prefer_compiled", "prefer_active", "prefer_used", "widen_outside_kb", "purpose",
    "temporal", "graph", "rerank", "rerank_max_candidates", "explain",
)
#: How many hits the sample of a cut page holds. No other number in the step's text is the same.
_SHOWN = 97


def _refused(error: Exception) -> dict[str, Any]:
    """The `error` of the reply that an agent gets when a search raises this one."""
    from . import agent_refusal, cli_ops

    return agent_refusal.reply(
        cli_ops.error_dict(error), error,
        command="ask_memory", called={}, parameters=(), write=False, full=False, envelope={},
    )["error"]


def _naming(refuse: Callable[[str], object]) -> dict[str, Any]:
    """`_refused` for the error that `refuse` raises about a word of the caller's, its message cut at each place of it."""
    word = "zzzz"
    try:
        refuse(word)
    except ValueError as error:
        refused = _refused(error)
        return {"code": refused["code"], "message": refused["message"].split(word)}
    raise AssertionError(f"nothing refuses {word}")


@functools.lru_cache(maxsize=8)
def _paging(_surface: Any) -> dict[str, Any]:
    """The depth of a continued page's ranking, what a request that names nothing digests, the next step of a cut page, and
    the answers to a value that no page follows from.

    A step is a JSON text, or None when the surface cannot call the search. The text of a ranked page's next one is cut
    where the count of the hits stands.
    """
    from . import commands, ranked_paging, read_next_action, unit_listing

    asked = inspect.signature(commands.op_ask_memory).parameters
    defaults = {name: asked[name].default for name in _DIGESTED}
    # `op_ask_memory` hands these three on in another form.
    prefer_compiled = defaults["prefer_compiled"]
    defaults |= {
        "prefer_compiled": prefer_compiled is not False,
        "prefer_source_passages": prefer_compiled is None,
        "mode": inspect.signature(commands.op_find).parameters["mode"].default,
    }

    def step(shown: int = 1, **fields: Any) -> str | None:
        move = read_next_action.move({"hits": [{}] * shown, **fields}, search=True)
        return None if move is None else json.dumps(move)

    def more(**fields: Any) -> list[str] | None:
        text = step(_SHOWN, more_may_match=True, continuation="", **fields)
        if text is None:
            return None
        parts = text.split(str(_SHOWN))
        if len(parts) != 2:
            # The engine puts the count in each place between the parts: the text must name it once.
            raise ValueError("the text of the next page names its count more than once")
        return parts

    listed = {"total": 1, "total_exact": True}
    return {
        "depth": ranked_paging.POOL_DEPTH,
        "defaults": defaults,
        "more": more(),
        "more_changed": more(list_changed=True),
        "narrow": step(more_may_match=True),
        "list_more": step(**listed, continuation=""),
        "list_more_changed": step(**listed, continuation="", list_changed=True),
        "list_changed": step(**listed, list_changed=True),
        "list_changed_summary": unit_listing.CHANGED_SUMMARY,
        "refused": {
            "not_returned": _refused(unit_listing.not_returned()),
            "different_search": _refused(unit_listing.different_search()),
            "not_continuable": _refused(unit_listing.not_continuable()),
        },
    }


def _pictures() -> dict[str, Any]:
    """How a picture's label reads, and how many linked pictures the hits of a search may point at."""
    from . import picture_pointers, picture_terms, preserve

    return {
        "kind": picture_terms.PICTURE_KIND,
        "separator": picture_terms._SEPARATOR,  # noqa: SLF001
        "trees": {
            tree.lower(): label for tree, label in preserve._ARTIFACT_TREE_LABELS.items()  # noqa: SLF001
        },
        "months": list(calendar.month_abbr)[1:],
        "pointers": picture_pointers.SEARCH_BUDGET.pointers,
        "links": picture_pointers.SEARCH_BUDGET.links,
        "more": picture_pointers.MORE,
    }


def _passages() -> dict[str, Any]:
    """How a page of an extraction is cut, for what the search reads of it and for the passage that a hit shows."""
    from . import embeddings, find_parts, media_processing, media_readings, preserve, provenance

    return {
        "heading": preserve._EXTRACTED_HEADING,  # noqa: SLF001
        "readings": [media_readings._OPEN, media_readings._CLOSE],  # noqa: SLF001
        "low_confidence": preserve.SIDECAR_LOW_CONFIDENCE_SENTINEL,
        "boundaries": [preserve.SIDECAR_PRESERVED_NOTES_SENTINEL, preserve.SIDECAR_ARTIFACT_SENTINEL],
        "legacy_artifact": preserve._LEGACY_ARTIFACT_HEADING,  # noqa: SLF001
        "legacy_notes": media_processing._PRESERVED_HEADING,  # noqa: SLF001
        "confidence": preserve.OCR_CONFIDENCE_FIELD,
        "origin": provenance.ORIGIN_MARK,
        "chunk_words": embeddings.MAX_WORDS_PER_CHUNK,
        "locate_words": find_parts._LOCATE_WORDS,  # noqa: SLF001
        "context": find_parts.CONTEXT_CHARS,
        "most": find_parts.MAX_PASSAGE_CHARS,
    }


def _parts() -> dict[str, str]:
    """How the pages that hold the further parts of a long extraction are filed below its Source page."""
    from . import extraction_parts

    return {"folder": extraction_parts.FOLDER_SUFFIX, "file": extraction_parts._PART_PREFIX}  # noqa: SLF001


def _frames() -> dict[str, str]:
    """Which kind of file keeps a picture of each of its scenes, and how their folder is named."""
    from . import media_engines, media_types, scene_frames

    [kind] = media_types.VISUAL_KINDS & media_engines.SPEECH_KINDS
    return {"kind": kind, "folder": scene_frames.FRAMES_DIR_SUFFIX}


def _values() -> dict[str, Any]:
    """The index of the small datasets' values, and what makes a record of it match (`dataset_values`)."""
    from . import dataset_values, query_data, source_inspection

    return {
        "file": dataset_values.STORE_NAME,
        "meta": dataset_values._meta(),  # noqa: SLF001
        "statuses": sorted(source_inspection.VALUE_STATUSES),
        "most_bytes": source_inspection.VALUE_DATASET_BYTES,
        "compact": [dataset_values.COMPACT_MIN_CHARS, dataset_values.COMPACT_MAX_CHARS],
        "part_fields": dataset_values.MAX_PART_FIELDS,
        "coverage": dataset_values.MIN_COVERAGE,
        "compensated": sum([0.1] * 10) == 1.0,
        "gate": [
            dataset_values.NOISE_GATE_MIN_DATASETS,
            dataset_values.NOISE_GATE_FRACTION,
            dataset_values.NOISE_GATE_MIN_COUNT,
        ],
        "most_records": dataset_values.MAX_CANDIDATE_RECORDS,
        "most_rows": dataset_values.MAX_ROWS_PER_QUERY,
        "most_hits": dataset_values.MAX_VALUE_HITS,
        "shape": {
            "rows": query_data._COMMON_RECORD_KEYS,  # noqa: SLF001
            "most_bytes": source_inspection.VALUE_RENDERING_BYTES,
            "value_chars": source_inspection.VALUE_MAX_CHARS,
            "window_chars": dataset_values.MAX_VALUE_PASSAGE_CHARS,
        },
    }


@functools.cache
def _constants() -> dict[str, Any]:
    """What no vault, request or setting changes while the worker runs."""
    from . import (
        collection_profiles,
        commands,
        dataset_values,
        find_corpus,
        lexstore,
        media_types,
        note_types,
        ocr_facts,
        page_citations,
        structured_collections,
        structured_filters,
        vault,
        vault_skills,
    )
    from .governance import page_admission
    from .vault_store import read as store_read
    from .vault_store import rederive

    return {
        "stemmer": importlib.metadata.version("snowballstemmer"),
        "unicode": unicodedata.unidata_version,
        "default_limit": inspect.signature(commands.op_ask_memory).parameters["limit"].default,
        "unknown_field": _naming(lambda name: structured_filters.compile_filter({name: {}})),
        "derived": {
            "overlay_revision_key": rederive.OVERLAY_REVISION,
            "registry_revision_key": rederive.REGISTRY_REVISION,
            "owner_schema_key": rederive.OWNER_SCHEMA,
            "owner_schema": rederive.OWNER_SCHEMA_VERSION,
            "admission_key": rederive.ADMISSION_VERSION,
            "admission": page_admission.FACTS_VERSION,
            "catalogue_schema": str(lexstore.SCHEMA_VERSION),
        },
        "behind": store_read._DERIVED_BEHIND_NOTICE,  # noqa: SLF001
        "waiting": {
            "one": commands._pages_waiting_notice(1),  # noqa: SLF001
            "more": commands._pages_waiting_notice(0).split("0"),  # noqa: SLF001 - cut where its number stands
        },
        "unit_notices": {
            "failed": commands._SEARCH_NOTICE_DEGRADED,  # noqa: SLF001
            "words_only": commands._SEARCH_NOTICE_WORDS_ONLY,  # noqa: SLF001
        },
        "pages": {
            "navigation": sorted(find_corpus.NAVIGATION_BASENAMES),
            "sources": vault.APPEND_ONLY_KB_SUBPATHS[0].lower(),
            "append_only": [name.lower() for name in vault.APPEND_ONLY_KB_SUBPATHS],
            "skill_file": vault_skills.SKILL_FILE,
            "skill_type": next(iter(note_types.shipped(note_types.agent_skill))).key,
            "card_suffixes": [suffix.lower() for suffix in dataset_values._CARD_SUFFIXES],  # noqa: SLF001
            "manifest": structured_collections.MANIFEST_FILENAME,
            "profiles": sorted(collection_profiles.PROFILES),
            "refuse_keys": list(UNPORTED_KEYS),
            "stopped": ocr_facts.INCOMPLETE_MARK,
        },
        "pictures": _pictures(),
        "passages": _passages(),
        "parts": _parts(),
        "frames": _frames(),
        "values": _values(),
        "cited_hits": page_citations.RECALL_HITS,
        "visual_kinds": sorted(media_types.VISUAL_KINDS),
    }


def _may_rerank() -> bool:
    from . import embeddings, find

    return bool(find.auto_rerank_allowed_by_policy() and embeddings.ranking_enabled())


def reranks(query: str, asked: bool | None) -> bool:
    """Whether the engine refuses this search for the reranker, which it does not have. It refuses before it searches,
    so each search that may need one counts: a long query, and any where vectors rank (``find_policy.should_rerank``)."""
    from . import find_policy

    if asked is not None or not query.strip() or not _may_rerank():
        return bool(asked)
    return not os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS") or find_policy.query_word_count(query) >= 5


def _settings(root: Path) -> dict[str, Any]:
    """What may change between two requests besides the vocabularies: settings, a rebuild of the vectors, the surface."""
    from . import capabilities, embeddings, mode, read_next_action
    from .governance import egress
    from .vocabulary import instances

    ranked_by_vectors = not os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS")
    return {
        "moves": _moves(capabilities.current_active_surface()),
        "moment_half": mode.int_setting(
            read_next_action.WINDOW_HALF_SETTING, read_next_action.DEFAULT_WINDOW_HALF_SECONDS,
        ),
        "auto_rerank": _may_rerank(),
        "embeddings": ranked_by_vectors,
        "vectors": _vectors(root) if ranked_by_vectors else None,
        "images": _images(root) if embeddings.clip_enabled() else None,
        "instances": instances.configuration(root) is not None,
        "release_gate": egress._OVERFETCH_CAP if egress.gate_state(root)[1] else None,  # noqa: SLF001
        "today": datetime.date.today().isoformat(),
    }


def search_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The frame's ``state.search``."""
    from . import capabilities

    root = Path(vault_root)
    overlays, (vocabulary, listing) = _kept_vocabulary(root)
    return {
        "overlays": overlays, **vocabulary, **_constants(), **_settings(root),
        "paging": _paging(capabilities.current_active_surface()),
        "listing": listing,
    }

"""Compiler-owned JSON-v1 projection templates; migrations own their execution."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Column,
    Computed,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    bindparam,
    case,
    func,
)
from sqlalchemy.dialects.sqlite import dialect, insert
from sqlalchemy.schema import CreateIndex, CreateTable

from ..query_engine.indexes import IndexDeclarationError, IndexKey, IndexSpec, normalize_indexes
from ..query_engine.scalars import MISSING, SCALAR_TYPES, scalar_key
from . import tables, title_fold


@dataclass(frozen=True, slots=True)
class ScalarProjection:
    field: str
    kind: str
    path: tuple[str | int, ...]
    #: A folded scalar holds the field's text under this fold. (field, fold) is its identity: the same
    #: field can also carry an exact scalar.
    fold: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectionPlan:
    collection_id: str
    generation: int
    scalars: tuple[ScalarProjection, ...]
    indexes: tuple[IndexSpec, ...]

    def __post_init__(self):
        try:
            if str(UUID(self.collection_id)) != self.collection_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError) as error:
            raise IndexDeclarationError("INVALID_INDEX_DECLARATION", "canonical collection UUID required", "collection_id") from error
        if type(self.generation) is not int or self.generation < 1:
            raise IndexDeclarationError("INVALID_INDEX_DECLARATION", "positive generation required", "generation")

    @property
    def table_name(self) -> str:
        return f"cq_{UUID(self.collection_id).hex}_{self.generation}"

    @property
    def index_names(self) -> tuple[str, ...]:
        return tuple(f"{self.table_name}_i{ordinal}" for ordinal in range(len(self.indexes)))

    def key_columns(self, field: str, fold: str | None = None) -> tuple[str, str]:
        for ordinal, scalar in enumerate(self.scalars):
            if scalar.field == field and scalar.fold == fold:
                return f"k{ordinal}_tag", f"k{ordinal}_key"
        raise KeyError(field)

    def rank_column(self, field: str, fold: str | None = None) -> str:
        return self.key_columns(field, fold)[0].removesuffix("_tag") + "_rank"

    @property
    def exact_indexes(self) -> tuple[tuple[str, IndexSpec], ...]:
        """Each authored index with its physical name; a folded index serves folded equality alone."""
        return tuple((name, index) for name, index in zip(self.index_names, self.indexes, strict=True)
                     if index.keys[0].fold is None)

    @property
    def ddl(self) -> tuple[str, ...]:
        return self.create_ddl()

    def create_ddl(self, *, temporary: bool = False) -> tuple[str, ...]:
        table = _declaration(self, temporary)
        return (str(CreateTable(table).compile(dialect=dialect())),
                *(str(CreateIndex(index).compile(dialect=dialect())) for index in sorted(table.indexes, key=lambda index: index.name)))

    @property
    def upsert(self):
        return _upsert(self)

    @property
    def upsert_sql(self) -> str:
        """The same Core statement compiled for dedicated raw query fixtures."""
        return _upsert_sql(self)

    def encode(self, values: Mapping) -> str:
        """Extract only declared scalar paths; authored field names stay in Python."""
        keys = []
        for scalar in self.scalars:
            value = values
            for part in scalar.path:
                if isinstance(part, str) and isinstance(value, Mapping):
                    value = value.get(part, MISSING)
                elif type(part) is int and isinstance(value, list | tuple) and part < len(value):
                    value = value[part]
                else:
                    value = MISSING
                    break
            keys.append(scalar_key(value, scalar.kind))
        return json.dumps(keys, separators=(",", ":"), allow_nan=False)


@lru_cache(maxsize=64)
def _declaration(plan: ProjectionPlan, temporary: bool) -> Table:
    metadata = MetaData()
    items = tables.item_rows.to_metadata(metadata)
    row_id = Column("row_id", Integer, *(() if temporary else (ForeignKey(items.c.row_id),)), primary_key=True)
    keys_json = Column("keys_json", Text, nullable=False)
    columns = [row_id, Column("item_key", Text, nullable=False, unique=True),
               Column("row_version", Integer, nullable=False), keys_json,
               CheckConstraint(func.json_valid(keys_json))]
    for ordinal in range(len(plan.scalars)):
        tag = func.json_extract(keys_json, f"$[{ordinal}][0]")
        columns.extend((
            Column(f"k{ordinal}_rank", Integer, Computed(case((tag == 0, 2), (tag == 1, 1), else_=0), persisted=False)),
            Column(f"k{ordinal}_tag", Integer, Computed(tag, persisted=False)),
            Column(f"k{ordinal}_key", Text(collation="BINARY"), Computed(func.json_extract(keys_json, f"$[{ordinal}][1]"), persisted=False)),
        ))
    table = Table(plan.table_name, metadata, *columns, schema="temp" if temporary else None, sqlite_strict=True)
    for name, index in zip(plan.index_names, plan.indexes, strict=True):
        keys: list[Any] = []
        for key in index.keys:
            tag, payload = plan.key_columns(key.field)
            keys.extend((table.c[plan.rank_column(key.field)].asc(), table.c[tag].asc(),
                         table.c[payload].desc() if key.direction == "desc" else table.c[payload].asc()))
        Index(name, *keys, table.c.item_key.asc())
    return table


@lru_cache(maxsize=64)
def _upsert(plan: ProjectionPlan):
    table = _declaration(plan, False)
    statement = insert(table).values({name: bindparam(name) for name in ("row_id", "item_key", "row_version", "keys_json")})
    return statement.on_conflict_do_update(index_elements=[table.c.row_id], set_={
        name: statement.excluded[name] for name in ("item_key", "row_version", "keys_json")})


@lru_cache(maxsize=64)
def _upsert_sql(plan: ProjectionPlan) -> str:
    return str(plan.upsert.compile(dialect=dialect()))


def folded_index(field: str) -> IndexSpec:
    """The internal single-key index of a field's text under the title fold, as this interpreter's Unicode database builds it."""
    return IndexSpec(f"{title_fold.FOLD}:{field}", (IndexKey(field, "asc", title_fold.FOLD, title_fold.unicode_version()),))


def _check_folded(folded: tuple[IndexSpec, ...], fields: Mapping) -> None:
    """Refuse a folded index that is not the store's own shape: one ascending key on a string field, once.

    They sit outside the declared-index budget: a manifest never declares one, so it cannot spend that budget.
    """
    seen = set()
    for index in folded:
        key = index.keys[0]
        if (len(index.keys) != 1 or key.fold != title_fold.FOLD or key.direction != "asc"
                or type(key.unicode_version) is not str or not key.unicode_version
                or fields.get(key.field, {}).get("type") != "string" or key.field in seen):
            raise IndexDeclarationError("INVALID_INDEX_DECLARATION", "a folded index keys one string field once", "indexes")
        seen.add(key.field)


def build_projection_plan(collection_id: str, fields: Mapping, indexes: tuple[IndexSpec, ...], *,
                          generation: int = 1, scalar_paths: Mapping | None = None,
                          payload_layout=None, file_role=None) -> ProjectionPlan:
    """Freeze a canonical collection's validated logical index intent.

    These templates do not install, backfill or mark a projection ready. Their
    caller must execute DDL and row maintenance inside its writer transaction.
    Folded indexes among ``indexes`` are the store's own and need a native payload layout.
    """
    folded = tuple(index for index in indexes if any(key.fold is not None for key in index.keys))
    # Reuse the declaration validator, including its count/path/direction caps.
    declarations = {index.name: {"keys": [{"field": key.field, "direction": key.direction}
                                          for key in index.keys]} for index in indexes if index not in folded}
    if len(declarations) != len(indexes) - len(folded):
        raise IndexDeclarationError("INVALID_INDEX_DECLARATION", "index names must be unique", "indexes")
    if folded and payload_layout is None:
        raise IndexDeclarationError("INVALID_INDEX_DECLARATION", "a folded index needs a native payload", "indexes")
    normalized = normalize_indexes(fields, declarations)
    _check_folded(folded, fields)
    scalars = []
    paths = {} if scalar_paths is None else scalar_paths
    for index in (*normalized, *folded):
        for key in index.keys:
            if any(scalar.field == key.field and scalar.fold == key.fold for scalar in scalars):
                continue
            kind = fields[key.field].get("type")
            path = paths.get(key.field, (key.field,))
            if kind not in SCALAR_TYPES or not isinstance(path, tuple) or not path or any(
                type(part) is not str and not (type(part) is int and part >= 0) for part in path
            ):
                raise IndexDeclarationError("INVALID_INDEX_DECLARATION", "declared scalar path required", f"fields.{key.field}")
            scalars.append(ScalarProjection(key.field, kind, path, key.fold))
    if payload_layout is not None:
        from .native_operands import FileRole
        from .native_projections import NativeProjectionPlan

        return NativeProjectionPlan(collection_id, generation, tuple(scalars), (*normalized, *folded), payload_layout,
                                    FileRole.STORE if file_role is None else FileRole(file_role))
    if file_role is not None:
        raise ValueError("a native file role requires its payload layout")
    return ProjectionPlan(collection_id, generation, tuple(scalars), normalized)

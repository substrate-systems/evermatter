"""Project declarations shared by search, ownership, routing and access decisions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def project_name(value: str) -> str:
    """The key a project name holds: the name without surrounding whitespace.

    A page, a collection manifest and the policy scope that selects them all read a name through
    this rule: a scope that trimmed differently from the page it selects would stop applying.
    """
    return value.strip()


def _names(value: object) -> set[str]:
    """The trimmed, non-blank project names one frontmatter value holds, read item by item at any depth."""
    out: set[str] = set()
    _add_names(value, out, set())
    return out


def _add_names(value: object, out: set[str], reading: set[int]) -> None:
    """Add the names in ``value`` to ``out``. Not a function inside `_names`: one that calls itself is a reference cycle,
    and each page read would leave one behind."""
    if isinstance(value, str):  # the common case first: one plain project name
        if name := project_name(value):
            out.add(name)
    elif isinstance(value, (list, tuple, set, frozenset)):
        if id(value) in reading:
            return
        reading.add(id(value))
        for item in value:
            _add_names(item, out, reading)
        reading.discard(id(value))
    elif value and not isinstance(value, (bool, Mapping)):
        _add_names(str(value), out, reading)


# A change to this rule (what `all_projects` or `single_project` reads as a page's projects)
# leaves rows derived under the old rule in every store. Move each generation that holds such
# rows, or older rows keep answering until their page changes:
#   - `page_admission.FACTS_VERSION`: the stored admission facts. It also gates project filters
#     on a store-mode vault while the stored version differs.
#   - the lexical catalogue identity, `lexstore.catalog_semantic_identity`: it moves with
#     `lexstore.SCHEMA_VERSION` or `semantic_index.PARSER_VERSION`.
#   - `context_catalogue.SCHEMA_VERSION`: the context catalogue.
#   - `working_set_index.SCHEMA_VERSION`: the working-set index.
def all_projects(fm: Mapping[Any, Any]) -> set[str]:
    """Every project a page's `project` and `projects` keys name.

    Frozen frontmatter holds a YAML list as a tuple (`semantic_contract`), and an unquoted
    wikilink (`[[travel]]`) parses as a nested list, so sequences and sets are read item by
    item at any depth: `str()` of a container is one wrong key that no page names. A mapping
    names no project, and neither does a boolean (YAML reads `project: no` or `yes` as one) or
    another false value, which the rule before item-by-item reading skipped too. A YAML alias
    cycle (`&p [*p]`) is skipped. A number or date is read as its text; case is kept.
    """
    return _names(fm.get("project")) | _names(fm.get("projects"))


def single_project(frontmatter: Mapping[Any, Any]) -> str | None:
    """A page's home project, for the readers that need one: graph, activation, relation and entity scoping.

    A page's `project` key names its home, whatever else `projects` lists. Without it, a `projects` list that
    names exactly one project gives that one. A `project` key that names several, and a page that names none
    or several only through `projects`, have no unambiguous home. Membership is `all_projects`, the union.
    """
    for key in ("project", "projects"):
        names = _names(frontmatter.get(key))
        if names:
            return next(iter(names)) if len(names) == 1 else None
    return None


def page_projects(frontmatter: Mapping[Any, Any]) -> tuple[str, ...]:
    """Stable order for stored projections and display."""
    return tuple(sorted(all_projects(frontmatter)))

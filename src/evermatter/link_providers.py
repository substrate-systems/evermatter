"""The provider policy of `evermatter save` and of the service's link fetch, read from a shipped pack.

Which providers keep the original is data, not code (`vocabulary/packs/core/link-providers.yaml`).
The command branches only on a row's closed `keeps` and `fallback` attributes, never on its key. A row that
carries `hosts` or `mime` instead is a `link-acquisition` row: it names the route that fetches a link, and
`keeps()` never reads it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache

from . import source_taxonomy
from .vocabulary import registry

PACK = "link-providers.yaml"
#: The two things a link can keep. The command implements exactly these.
# nosemgrep: ep-word-set -- closed protocol values of the `keeps` attribute, not provider names.
KEEPS = frozenset({"original", "link"})
#: The routes the service implements for a fetched link; a row names one. `link-only` fetches nothing.
# nosemgrep: ep-word-set -- the closed set of routes that `link_acquisition` implements, not vocabulary.
ROUTES = frozenset({"direct-http", "page-capture", "feed-list", "link-only"})
#: What a row says for one deployment column, and the columns themselves.
# nosemgrep: ep-word-set -- closed states of a row's deployment column; the service implements exactly these.
STATES = ("on", "off", "link-only")
# nosemgrep: ep-word-set -- the closed deployment columns that the deployment setting selects.
COLUMNS = ("personal", "hosted", "business")
# nosemgrep: ep-word-set -- the closed answers a column gives for a TDM reservation; the service implements exactly these.
RESERVATIONS = ("record", "link-only")
_EXTRACTOR_ATTRIBUTES = {"extractor", "keeps", "fallback", "canonical", "source_kind"}
_ACQUISITION_ATTRIBUTES = {"hosts", "mime", "route", "max_bytes", "source_kind", "deployments", "reason", "magic"}
#: The most bytes a row may allow: the Cloud broker's grant carries this ceiling (`artifact_broker`).
MAX_ROW_BYTES = 200 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Magic:
    """The bytes that a file of a row's types starts with, at `offset`: a signature its format fixes."""

    offset: int
    prefix: bytes


@dataclass(frozen=True, slots=True)
class ProviderRow:
    extractor: str | None
    #: `original` or `link` on an extractor row and on the fallback; None on an acquisition row.
    keeps: str | None
    fallback: bool
    #: The page address of one item as `https://host/path/{id}`, so every form of a link shares one saved address.
    canonical: str | None = None
    #: The shipped source kind its Source is filed under (`source-kinds.yaml`), checked when the pack loads.
    source_kind: str | None = None
    #: An acquisition row matches by the host suffixes in `hosts` or by the content types in `mime`.
    key: str = ""
    hosts: tuple[str, ...] = ()
    mime: tuple[str, ...] = ()
    route: str | None = None
    max_bytes: int = 0
    #: The state of this row in each deployment column (`COLUMNS`).
    deployments: tuple[tuple[str, str], ...] = ()
    #: Why the row keeps only the link, in a sentence the caller can repeat.
    reason: str | None = None
    #: A direct-http row's file signatures; a response whose bytes match none is not the expected content.
    magic: tuple[Magic, ...] = ()

    @property
    def acquisition(self) -> bool:
        return bool(self.hosts or self.mime)

    def state(self, column: str) -> str:
        """The row's state in a deployment column; the fallback keeps only the link in every column."""
        if self.fallback:
            return "link-only"
        return dict(self.deployments)[column]


def _invalid(entry: registry.Entry, detail: str) -> registry.RegistryError:
    return registry.RegistryError(f"INVALID_LINK_PROVIDER: {entry.key}: {detail}")


def parse(entries: Sequence[registry.Entry]) -> tuple[ProviderRow, ...]:
    """The rows of a pack, or a RegistryError when a row is malformed or the fallback is not exactly one."""
    rows: list[ProviderRow] = []
    seen: set[str] = set()
    for entry in entries:
        attributes = entry.attributes
        if "hosts" in attributes or "mime" in attributes:
            rows.append(_acquisition_row(entry))
        else:
            rows.append(_extractor_row(entry, seen))
    fallbacks = sum(row.fallback for row in rows)
    if fallbacks != 1:
        raise registry.RegistryError(
            f"INVALID_LINK_PROVIDER: exactly one row sets fallback: true; found {fallbacks}")
    return tuple(rows)


def _extractor_row(entry: registry.Entry, seen: set[str]) -> ProviderRow:
    attributes = entry.attributes
    unknown = set(attributes) - _EXTRACTOR_ATTRIBUTES - {"reason"}
    if unknown:
        raise _invalid(entry, f"remove the attribute {sorted(unknown)[0]}")
    keeps = attributes.get("keeps")
    if keeps not in KEEPS:
        raise _invalid(entry, f"keeps must be one of {', '.join(sorted(KEEPS))}")
    fallback = attributes.get("fallback", False)
    if not isinstance(fallback, bool):
        raise _invalid(entry, "fallback must be true or false")
    extractor = attributes.get("extractor")
    if fallback == (extractor is not None):
        raise _invalid(entry, "a row sets either an extractor or fallback: true")
    if extractor is not None:
        if not isinstance(extractor, str) or not extractor.strip() or extractor in seen:
            raise _invalid(entry, "extractor must be one new non-empty name")
        seen.add(extractor)
    canonical = attributes.get("canonical")
    if canonical is not None and (
        fallback
        or not isinstance(canonical, str)
        or not canonical.startswith("https://")
        or canonical.count("{id}") != 1
        or any(character in canonical for character in "?#\n ")
    ):
        raise _invalid(entry, "canonical is one https address with a single {id}, on an extractor row")
    source_kind = attributes.get("source_kind")
    if source_kind not in source_taxonomy.builtin_kinds():
        raise _invalid(entry, "source_kind must name a shipped source kind")
    reason = attributes.get("reason")
    if reason is not None and not (fallback and _one_line(reason)):
        raise _invalid(entry, "reason is one line of text, on the fallback row")
    return ProviderRow(
        extractor=extractor, keeps=keeps, fallback=fallback, canonical=canonical, source_kind=source_kind,
        key=entry.key, reason=reason,
    )


def _one_line(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\n" not in value and value == value.strip()


def _names(entry: registry.Entry, field: str, shaped: Callable[[str], bool]) -> tuple[str, ...]:
    values = entry.attributes.get(field, ())
    if (
        not isinstance(values, list)
        or not values
        or not all(isinstance(value, str) and shaped(value) for value in values)
    ):
        raise _invalid(entry, f"{field} is a list of lower-case names of the form its matcher takes")
    return tuple(values)


def is_host_suffix(value: str) -> bool:
    """Whether `value` is a lower-case domain such as `example.com`, the form a host row and a host override name."""
    return "." in value and value == value.lower() and not value.startswith(".") and all(
        part and part.replace("-", "").isalnum() for part in value.split(".")
    )


def _is_mime(value: str) -> bool:
    kind, _, subtype = value.partition("/")
    return bool(kind and subtype) and value == value.lower() and ";" not in value and " " not in value


def _acquisition_row(entry: registry.Entry) -> ProviderRow:
    attributes = entry.attributes
    unknown = set(attributes) - _ACQUISITION_ATTRIBUTES
    if unknown:
        raise _invalid(entry, f"remove the attribute {sorted(unknown)[0]}")
    if ("hosts" in attributes) == ("mime" in attributes):
        raise _invalid(entry, "a row matches by hosts or by mime, not both")
    hosts = _names(entry, "hosts", is_host_suffix) if "hosts" in attributes else ()
    mime = _names(entry, "mime", _is_mime) if "mime" in attributes else ()
    route = attributes.get("route")
    if route not in ROUTES:
        raise _invalid(entry, f"route must be one of {', '.join(sorted(ROUTES))}")
    max_bytes = attributes.get("max_bytes")
    if type(max_bytes) is not int or not 0 <= max_bytes <= MAX_ROW_BYTES or (route != "link-only" and max_bytes == 0):
        raise _invalid(entry, f"max_bytes is a whole number of bytes up to {MAX_ROW_BYTES}, above zero unless the route is link-only")
    if attributes.get("source_kind") not in source_taxonomy.builtin_kinds():
        raise _invalid(entry, "source_kind must name a shipped source kind")
    states = attributes.get("deployments")
    # Quoted in the pack: YAML 1.1 reads a bare on or off as a boolean.
    if not isinstance(states, dict) or set(states) != set(COLUMNS) or any(state not in STATES for state in states.values()):
        raise _invalid(entry, f"deployments names {', '.join(COLUMNS)}, each as a quoted {', '.join(STATES)}")
    reason = attributes.get("reason")
    if reason is not None and not _one_line(reason):
        raise _invalid(entry, "reason is one line of text")
    if hosts and reason is None and any(state != "on" for state in states.values()):
        raise _invalid(entry, "a host row that is not on everywhere gives its reason")
    return ProviderRow(
        extractor=None, keeps=None, fallback=False, source_kind=attributes["source_kind"], key=entry.key,
        hosts=hosts, mime=mime, route=route, max_bytes=max_bytes,
        deployments=tuple((column, states[column]) for column in COLUMNS), reason=reason,
        magic=_magic(entry, route),
    )


def _magic(entry: registry.Entry, route: str) -> tuple[Magic, ...]:
    raw = entry.attributes.get("magic", [])
    if (route == "direct-http") != bool(raw) or not isinstance(raw, list):
        raise _invalid(entry, "a direct-http row lists the signatures `magic` of its files, and no other row does")
    found: list[Magic] = []
    for item in raw:
        offset, digits = (item.get("at"), item.get("hex")) if isinstance(item, dict) and set(item) == {"at", "hex"} else (None, None)
        try:
            prefix = bytes.fromhex(digits) if isinstance(digits, str) else b""
        except ValueError:
            prefix = b""
        if type(offset) is not int or not 0 <= offset <= 64 or not prefix:
            raise _invalid(entry, "each magic entry is {at: byte offset, hex: signature bytes}")
        found.append(Magic(offset, prefix))
    return tuple(found)


@cache
def rows() -> tuple[ProviderRow, ...]:
    """The shipped rows. A malformed shipped pack is a build defect and raises."""
    return parse(registry.pack_entries(PACK))


@cache
def _reservation_actions() -> dict[str, str]:
    """The pack's `columns` map: what a site's TDM reservation does under each deployment column."""
    import yaml  # noqa: PLC0415 - a pack read, alongside the entries' own

    data = yaml.safe_load(registry.pack_text(PACK))
    columns = data.get("columns") if isinstance(data, dict) else None
    if (
        not isinstance(columns, dict)
        or set(columns) != set(COLUMNS)
        or not all(
            isinstance(value, dict) and set(value) == {"reservation"} and value["reservation"] in RESERVATIONS
            for value in columns.values())
    ):
        raise RuntimeError(
            f"{PACK} is malformed: `columns` names {', '.join(COLUMNS)}, each with a reservation of "
            f"{' or '.join(RESERVATIONS)}")
    return {name: value["reservation"] for name, value in columns.items()}


def reservation_action(column: str) -> str:
    """What a site's TDM reservation does under this deployment column: `record` or `link-only`."""
    return _reservation_actions()[column]


def reservation_columns(action: str) -> frozenset[str]:
    """The deployment columns whose pack entry declares this reservation action, without naming them in code."""
    return frozenset(name for name, value in _reservation_actions().items() if value == action)


def keeps(extractor: str | None) -> str:
    """What to keep for a link the resolver's URL match gave `extractor` for: `original` or `link`."""
    for row in rows():
        if row.extractor is not None and row.extractor == extractor:
            return row.keeps
    return next(row.keeps for row in rows() if row.fallback)


def canonical_url(extractor: str | None, provider_id: str | None) -> str | None:
    """The one page address that every form of an item's link shares, or None when its row names none."""
    if not extractor or not provider_id:
        return None
    for row in rows():
        if row.extractor == extractor and row.canonical:
            return row.canonical.replace("{id}", provider_id)
    return None


def source_kind(extractor: str | None) -> str:
    """The shipped source kind a link's Source is filed under, from the row that `keeps` reads."""
    for row in rows():
        if row.extractor is not None and row.extractor == extractor:
            return row.source_kind
    return next(row.source_kind for row in rows() if row.fallback)

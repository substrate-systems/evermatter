"""The provider policy of `evermatter save` and of the service's link fetch, read from a shipped pack.

Which providers keep the original is data, not code (`vocabulary/packs/core/link-providers.yaml`).
The command branches only on a row's closed `keeps` and `fallback` attributes, never on its key. A row that
carries `hosts` or `mime` instead is a `link-acquisition` row: it names the route that fetches a link, and
`keeps()` never reads it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

from . import bounded_yaml, source_taxonomy
from .vocabulary import registry

PACK = "link-providers.yaml"
#: The two things a link can keep. The command implements exactly these.
# nosemgrep: ep-word-set -- closed protocol values of the `keeps` attribute, not provider names.
KEEPS = frozenset({"original", "link"})
#: What a row says for one deployment column, and the columns themselves.
# nosemgrep: ep-word-set -- closed states of a row's deployment column; the service implements exactly these.
STATES = ("on", "off", "link-only")
# nosemgrep: ep-word-set -- the closed deployment columns that the deployment setting selects.
COLUMNS = ("personal", "hosted", "business")
_EXTRACTOR_ATTRIBUTES = {"extractor", "keeps", "fallback", "canonical", "source_kind"}
_ACQUISITION_ATTRIBUTES = {
    "hosts", "mime", "route", "max_bytes", "source_kind", "deployments", "reason", "magic",
    "canonical_url", "id_from", "id_shape", "resolver", "platform", "search",
}
_SEARCH_ATTRIBUTES = {"deployments", "page_bound", "channel_id_shape", "handle_shape", "channel_path", "moment_url", "pages"}
#: The most entries that a row may ask of one listing page.
MAX_PAGE_BOUND = 50
#: The matchers an `id_from` entry picks exactly one of, and the extractors it picks exactly one of.
_ID_FROM_MATCHERS = ("host", "path", "path_prefix")
_ID_FROM_EXTRACTORS = ("query", "segment")
#: The most bytes a row may allow: the Cloud broker's grant carries this ceiling (`artifact_broker`).
MAX_ROW_BYTES = 200 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Magic:
    """The bytes that a file of a row's types starts with, at `offset`: a signature its format fixes.

    A signature that names one type carries it as `type` with the `ending` of its file names: the file is then kept as
    that type, whatever the site called it. A signature without them keeps the declared type.
    """

    offset: int
    prefix: bytes
    type: str | None = None
    ending: str | None = None


@dataclass(frozen=True, slots=True)
class IdFrom:
    """One place a link form may carry the item's id: a matcher (`host`, `path` or `path_prefix`) plus an
    extractor (`query` names the query parameter, `segment` the path segment counting non-empty parts)."""

    host: str | None = None
    path: str | None = None
    path_prefix: str | None = None
    query: str | None = None
    segment: int | None = None


class SearchPage(NamedTuple):
    """One listing of a platform: the resolver's extractor for it and the address with `{query}` and `{channel}` slots."""

    extractor: str
    address: str


@dataclass(frozen=True, slots=True)
class Search:
    """What a row says about finding its videos: the listings, the shape of a maker's names, and where it is on."""

    pages: tuple[tuple[str, SearchPage], ...]
    page_bound: int
    channel_id_shape: re.Pattern[str]
    handle_shape: re.Pattern[str]
    #: The path of a channel's page by id, with one `{channel}` slot.
    channel_path: str
    #: The address of one second of a video, with an `{id}` and a `{seconds}` slot.
    moment_url: str
    deployments: tuple[tuple[str, str], ...]

    def page(self, kind: str) -> SearchPage:
        return dict(self.pages)[kind]


class CanonicalAddress(NamedTuple):
    """What `canonical_address` derives: the canonical address of the item a link names, and its id."""

    address: str
    item_id: str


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
    #: A host row that maps its links to one item carries the canonical address template `canonical_url`,
    #: the places `id_from` a link form holds the id, and the compiled `id_shape` an id must match.
    canonical_url: str | None = None
    id_from: tuple[IdFrom, ...] | None = None
    id_shape: re.Pattern[str] | None = None
    #: A `media-text` row names the one extractor of the resolver that may read its links (yt-dlp's extractor name).
    resolver: str | None = None
    #: The short name that a caller gives for this row's site, and how its videos are found.
    platform: str | None = None
    search: Search | None = None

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
    if route not in routes():
        raise _invalid(entry, f"route must be one of {', '.join(sorted(routes()))}")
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
    canonical_url, id_from, id_shape = _canonical(entry, hosts)
    resolver = _resolver(entry, route, hosts, canonical_url)
    # Only the personal server installs the resolver, so a hosted or business column has no supplier for this route.
    if route == "media-text" and any(state == "on" for column, state in states.items() if column != "personal"):
        raise _invalid(entry, "a media-text row is on only in the personal column, because only the personal server runs the resolver")
    return ProviderRow(
        extractor=None, keeps=None, fallback=False, source_kind=attributes["source_kind"], key=entry.key,
        hosts=hosts, mime=mime, route=route, max_bytes=max_bytes,
        deployments=tuple((column, states[column]) for column in COLUMNS), reason=reason,
        magic=_magic(entry, route, mime), canonical_url=canonical_url, id_from=id_from, id_shape=id_shape,
        resolver=resolver, platform=_platform(entry, route), search=_search(entry, hosts),
    )


def _resolver(entry: registry.Entry, route: str, hosts: tuple[str, ...], canonical_url: str | None) -> str | None:
    """A `media-text` host row names its resolver extractor and a canonical address; no other row carries `resolver`."""
    resolver = entry.attributes.get("resolver")
    if route != "media-text":
        if resolver is not None:
            raise _invalid(entry, "only a media-text row names a resolver")
        return None
    if not hosts or canonical_url is None:
        raise _invalid(entry, "a media-text row matches hosts and carries canonical_url, id_from and id_shape")
    # An extractor name is a closed token of yt-dlp's own naming (letters and digits), so it never carries a path or option.
    if not isinstance(resolver, str) or not resolver.isascii() or not resolver.isalnum():
        raise _invalid(entry, "a media-text row names its resolver extractor, letters and digits only")
    return resolver


def _platform(entry: registry.Entry, route: str) -> str | None:
    platform = entry.attributes.get("platform")
    if platform is None:
        return None
    if route != "media-text" or not isinstance(platform, str) or not platform.isascii() or not platform.isalnum() or platform != platform.lower():
        raise _invalid(entry, "platform is one short lower-case name, on a media-text row")
    return platform


def _shape(entry: registry.Entry, value: object, field: str) -> re.Pattern[str]:
    try:
        # A format check over one field, which the vocabulary-in-registries rule (C6) allows.
        return re.compile(value) if isinstance(value, str) else _refuse_shape(entry, field)
    except re.error:
        return _refuse_shape(entry, field)


def _refuse_shape(entry: registry.Entry, field: str) -> re.Pattern[str]:
    raise _invalid(entry, f"{field} is a regular expression")


def _search(entry: registry.Entry, hosts: tuple[str, ...]) -> Search | None:
    """The row's `search`: a closed set of listings, each at an address of the row's own hosts with the slots it needs."""
    from .link_resolver_child import PAGE_SLOTS, on_hosts

    raw = entry.attributes.get("search")
    if raw is None:
        return None
    if entry.attributes.get("platform") is None:
        raise _invalid(entry, "a row with search names its platform")
    if not isinstance(raw, dict) or set(raw) != _SEARCH_ATTRIBUTES:
        raise _invalid(entry, f"search carries exactly {', '.join(sorted(_SEARCH_ATTRIBUTES))}")
    pages = raw["pages"]
    if not isinstance(pages, dict) or set(pages) != set(PAGE_SLOTS):
        raise _invalid(entry, f"search.pages names exactly {', '.join(sorted(PAGE_SLOTS))}")
    parsed = []
    for kind, slots in PAGE_SLOTS.items():
        page = pages[kind]
        if not isinstance(page, dict) or set(page) != {"extractor", "address"}:
            raise _invalid(entry, f"search.pages.{kind} carries an extractor and an address")
        extractor, address = page["extractor"], page["address"]
        if not isinstance(extractor, str) or not extractor.isascii() or not extractor.isalnum():
            raise _invalid(entry, f"search.pages.{kind} names its extractor, letters and digits only")
        if not isinstance(address, str) or not on_hosts(address, list(hosts)) or any(
                address.count("{" + slot + "}") != (slot in slots) for slot in ("query", "channel")):
            raise _invalid(entry, f"search.pages.{kind} is an https address on the row's hosts with one slot for {' and '.join(slots)}")
        parsed.append((kind, SearchPage(extractor, address)))
    bound, states, channel_path = raw["page_bound"], raw["deployments"], raw["channel_path"]
    if type(bound) is not int or not 1 <= bound <= MAX_PAGE_BOUND:
        raise _invalid(entry, f"search.page_bound is a whole number up to {MAX_PAGE_BOUND}")
    if not isinstance(states, dict) or set(states) != set(COLUMNS) or any(state not in ("on", "off") for state in states.values()):
        raise _invalid(entry, f"search.deployments names {', '.join(COLUMNS)}, each as a quoted on or off")
    if any(state == "on" for column, state in states.items() if column != "personal"):
        raise _invalid(entry, "search is on only in the personal column, because only the personal server runs the resolver")
    if not _is_path(channel_path) or channel_path.count("{channel}") != 1:
        raise _invalid(entry, "search.channel_path is a path with one {channel}")
    moment_url = raw["moment_url"]
    if not isinstance(moment_url, str) or not on_hosts(moment_url, list(hosts)) or any(
            moment_url.count(slot) != 1 for slot in ("{id}", "{seconds}")):
        raise _invalid(entry, "search.moment_url is an https address on the row's hosts with one {id} and one {seconds}")
    return Search(
        pages=tuple(parsed), page_bound=bound, channel_id_shape=_shape(entry, raw["channel_id_shape"], "search.channel_id_shape"),
        handle_shape=_shape(entry, raw["handle_shape"], "search.handle_shape"), channel_path=channel_path, moment_url=moment_url,
        deployments=tuple((column, states[column]) for column in COLUMNS),
    )


def searchable(column: str) -> tuple[ProviderRow, ...]:
    """The rows whose videos this deployment column can search, in the pack's order."""
    return tuple(row for row in rows() if row.search is not None and dict(row.search.deployments)[column] == "on")


def searched_hosts(row: ProviderRow) -> tuple[str, ...]:
    """The hosts that a search and a read of this row open."""
    addresses = [page.address for _, page in row.search.pages] if row.search is not None else []
    opened = {urlsplit(address).hostname or "" for address in (*addresses, row.canonical_url or "")}
    return tuple(sorted({*opened, row.hosts[0]} - {""}))


def _canonical(
    entry: registry.Entry, hosts: tuple[str, ...],
) -> tuple[str | None, tuple[IdFrom, ...] | None, re.Pattern[str] | None]:
    """A host row's canonical-address attributes, all three together or none; a mime row never carries them."""
    attributes = entry.attributes
    present = {"canonical_url", "id_from", "id_shape"} & set(attributes)
    if not present:
        return None, None, None
    if not hosts or present != {"canonical_url", "id_from", "id_shape"}:
        raise _invalid(entry, "a host row carries canonical_url, id_from and id_shape together, or none")
    canonical_url = attributes["canonical_url"]
    if (
        not isinstance(canonical_url, str)
        or not canonical_url.startswith("https://")
        or canonical_url.count("{id}") != 1
        or any(character in canonical_url for character in "#\n ")
    ):
        raise _invalid(entry, "canonical_url is one https address with a single {id}")
    id_from = _id_from(entry)
    shape = attributes["id_shape"]
    if not isinstance(shape, str):
        raise _invalid(entry, "id_shape is a regular expression an item id matches")
    try:
        # `id_shape` is a format check over one field, which the vocabulary-in-registries rule (C6) allows.
        id_shape = re.compile(shape)
    except re.error:
        raise _invalid(entry, "id_shape is a regular expression an item id matches") from None
    return canonical_url, id_from, id_shape


def _id_from(entry: registry.Entry) -> tuple[IdFrom, ...]:
    raw = entry.attributes.get("id_from")
    if not isinstance(raw, list) or not raw or not all(isinstance(item, dict) for item in raw):
        raise _invalid(entry, "id_from is a list of entries, each with one matcher and one extractor")
    entries: list[IdFrom] = []
    for item in raw:
        matchers = [name for name in _ID_FROM_MATCHERS if name in item]
        extractors = [name for name in _ID_FROM_EXTRACTORS if name in item]
        if (
            set(item) - set(_ID_FROM_MATCHERS + _ID_FROM_EXTRACTORS)
            or len(matchers) != 1
            or len(extractors) != 1
        ):
            raise _invalid(
                entry,
                "each id_from entry sets exactly one of host, path, path_prefix and one of query, segment",
            )
        host, path, path_prefix = item.get("host"), item.get("path"), item.get("path_prefix")
        query, segment = item.get("query"), item.get("segment")
        if (
            (host is not None and not is_host_suffix(host))
            or (path is not None and not _is_path(path))
            or (path_prefix is not None and not _is_path(path_prefix))
            or (query is not None and not _is_query(query))
            or (segment is not None and (type(segment) is not int or segment < 0))
        ):
            raise _invalid(entry, "an id_from matcher is a host suffix or a / path, a query name or a segment index")
        entries.append(IdFrom(host=host, path=path, path_prefix=path_prefix, query=query, segment=segment))
    return tuple(entries)


def _is_path(value: object) -> bool:
    return isinstance(value, str) and value.startswith("/") and " " not in value


def _is_query(value: object) -> bool:
    return isinstance(value, str) and bool(value) and not any(c in value for c in "&#=?")


def _magic(entry: registry.Entry, route: str, mime: tuple[str, ...]) -> tuple[Magic, ...]:
    raw = entry.attributes.get("magic", [])
    if (route == "direct-http") != bool(raw) or not isinstance(raw, list):
        raise _invalid(entry, "a direct-http row lists the signatures `magic` of its files, and no other row does")
    found: list[Magic] = []
    for item in raw:
        fields = item if isinstance(item, dict) and set(item) in ({"at", "hex"}, {"at", "hex", "type", "ending"}) else {}
        offset, digits, kind, ending = (fields.get(name) for name in ("at", "hex", "type", "ending"))
        try:
            prefix = bytes.fromhex(digits) if isinstance(digits, str) else b""
        except ValueError:
            prefix = b""
        if type(offset) is not int or not 0 <= offset <= 64 or not prefix:
            raise _invalid(entry, "each magic entry is {at: byte offset, hex: signature bytes}, with type and ending together or neither")
        if "type" in fields and (
                kind not in mime or not isinstance(ending, str) or not ending.isascii() or not ending.isalnum() or ending != ending.lower()):
            raise _invalid(entry, "a magic entry's type is one of the row's mime, and its ending is lower-case letters and digits")
        found.append(Magic(offset, prefix, kind, ending))
    return tuple(found)


@cache
def rows() -> tuple[ProviderRow, ...]:
    """The shipped rows. A malformed shipped pack is a build defect and raises."""
    return parse(registry.pack_entries(PACK))


@cache
def _pack_document() -> dict:
    """The pack's own top-level keys (`routes`, `reservations`, `columns`), read beside its entries."""
    data = bounded_yaml.safe_load(registry.pack_text(PACK))
    if not isinstance(data, dict):
        raise RuntimeError(f"{PACK} is malformed: it is a mapping with `entries`")
    return data


@cache
def routes() -> frozenset[str]:
    """The routes a row may name, from the pack's `routes` list: the one source that the service and cellctl read.

    `link_acquisition` implements each route; `link-only` fetches nothing. The pack carries the list, not a copy in
    code, because cellctl runs without the service's code and validates a cell's route overrides against it.
    """
    declared = _pack_document().get("routes")
    if not isinstance(declared, list) or not declared or not all(isinstance(name, str) and name for name in declared):
        raise RuntimeError(f"{PACK} is malformed: `routes` lists the routes a row may name")
    return frozenset(declared)


@cache
def _reservation_actions() -> dict[str, str]:
    """The pack's `columns` map: what a site's TDM reservation does under each deployment column."""
    data = _pack_document()
    columns = data.get("columns")
    declared = data.get("reservations")  # the pack's closed answers, not a list here
    if (
        not isinstance(columns, dict)
        or not isinstance(declared, list)
        or set(columns) != set(COLUMNS)
        or not all(
            isinstance(value, dict) and set(value) == {"reservation"} and value["reservation"] in declared
            for value in columns.values())
    ):
        raise RuntimeError(
            f"{PACK} is malformed: `columns` names {', '.join(COLUMNS)}, each with a reservation that "
            "`reservations` declares")
    return {name: value["reservation"] for name, value in columns.items()}


def reservation_action(column: str) -> str:
    """What a site's TDM reservation does under this deployment column: `record` or `link-only`."""
    return _reservation_actions()[column]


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


def matched_source_kind(extractor: str | None) -> str | None:
    """The source kind of the row that names `extractor`, or None: the fallback row's kind suits a saved note, not a media file."""
    return next((row.source_kind for row in rows() if row.extractor is not None and row.extractor == extractor), None)


def canonical_address(row: ProviderRow, url: str) -> CanonicalAddress | None:
    """The canonical address of the item a link under a host row names, or None when no `id_from` entry
    yields an id that matches the row's `id_shape`. Entries are tried in order; each applies when its
    matcher fits the link."""
    if not row.id_from or row.canonical_url is None or row.id_shape is None:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    query = parse_qs(parts.query)
    segments = [part for part in path.split("/") if part]
    for entry in row.id_from:
        if entry.host is not None and not _host_matches(host, entry.host):
            continue
        if entry.path is not None and path != entry.path:
            continue
        if entry.path_prefix is not None and not path.startswith(entry.path_prefix):
            continue
        item_id = ""
        if entry.query is not None:
            values = query.get(entry.query, [])
            item_id = values[0] if values else ""
        elif entry.segment is not None and entry.segment < len(segments):
            item_id = segments[entry.segment]
        if item_id and row.id_shape.fullmatch(item_id):
            return CanonicalAddress(row.canonical_url.replace("{id}", item_id), item_id)
    return None


def _host_matches(host: str, suffix: str) -> bool:
    """Whether `host` is `suffix` or under it, the rule a row's `hosts` applies to a link's host."""
    return host == suffix or host.endswith("." + suffix)


def source_kind(extractor: str | None) -> str:
    """The shipped source kind a link's Source is filed under, from the row that `keeps` reads."""
    return matched_source_kind(extractor) or next(row.source_kind for row in rows() if row.fallback)

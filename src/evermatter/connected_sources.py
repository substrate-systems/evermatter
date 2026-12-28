"""The providers `record_memory` reaches for a person, read from a shipped pack (`connected-sources`).

Which providers exist, where they live and what shape their requests take is data, not code
(`vocabulary/packs/core/connected-sources.yaml`). Code branches only on a row's closed `role`, `credential`,
cursor `unit` and deployment state, never on its key. The pack is read as shipped: a row names an outbound host, so
a vault overlay changes nothing.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from . import cloud_address, link_providers
from .vocabulary import registry

if TYPE_CHECKING:
    from .cli_ops import OpError

PACK = "connected-sources.yaml"
# nosemgrep: ep-word-set -- the closed roles that `record_memory` implements: refresh_source and deliver_list.
ROLES = ("source", "destination")
# nosemgrep: ep-word-set -- the closed credential kinds the service implements; none needs no secret.
CREDENTIALS = ("none",)
# nosemgrep: ep-word-set -- the closed units of a cursor or an expiry number.
UNITS = {"seconds": 1, "milliseconds": 1000}
# nosemgrep: ep-word-set -- the closed states of a deployment column; a provider is reachable or not.
STATES = ("on", "off")
# nosemgrep: ep-word-set -- the closed ownership proofs the service implements: a connection that its owner made in Home.
OWNERSHIPS = ("home_connection",)
#: The deployment columns that may reach a provider with no ownership proof: a personal server serves its owner only.
_OWNER_ONLY_COLUMNS = ("personal",)
_COMMON = {"role", "credential", "url", "deployments", "reason", "max_bytes", "wait_header"}
#: Only a source paces its requests: it sends several in one call, and a delivery sends one.
_SOURCE = _COMMON | {"interval_ms", "account", "cursor", "page", "overlap_seconds", "max_pages", "collection", "import",
                     "count", "export", "duplicate_window_seconds", "duplicate_fields", "ownership",
                     "cloud_cadence_seconds", "account_case"}
#: The source attributes a row may leave out.
# nosemgrep: ep-word-set -- closed attribute names of the pack's row schema
_SOURCE_OPTIONAL = frozenset({"count", "export", "duplicate_window_seconds", "duplicate_fields", "ownership",
                              "cloud_cadence_seconds", "account_case"})
#: The one value of `account_case`: the provider gives names that differ only in letter case to one account.
CASE_IGNORED = "ignored"
#: The importer formats whose rows are JSON objects, which the row's own import mapping reads (`export`).
# nosemgrep: ep-word-set -- a closed subset of the importer's own formats
_EXPORT_FORMATS = ("ndjson", "json-array")
#: The longest duplicate window a row may name: a day.
MAX_DUPLICATE_WINDOW_SECONDS = 86_400
#: The shortest and the longest cadence a row may name for Cloud.
CLOUD_CADENCE_BOUNDS = (15 * 60, 30 * 86_400)
_DESTINATION = _COMMON | {"request", "item_keys", "max_items", "answer", "cloud_limits"}
#: The largest answer a row may allow the service to read in memory.
MAX_ROW_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Cursor:
    param: str
    item: str
    field: str
    #: How many cursor units make one second (`UNITS`).
    per_second: int


@dataclass(frozen=True, slots=True)
class Duplicates:
    """How two rows of one play reported by two submission paths are found and marked (`source_duplicates`)."""

    window_seconds: int
    #: The field naming the submission path; a row without it is never matched.
    client: str
    #: The field naming the recording, compared when both rows carry it.
    recording: str
    #: The fields compared, normalised and case-blind, when either row lacks `recording`.
    text: tuple[str, ...]
    #: The boolean field that a marked row gets false in; a row without it counts.
    counted: str
    #: The field that a marked row gets its counted partner's item key in.
    of: str


@dataclass(frozen=True, slots=True)
class CloudLimits:
    """How many requests the platform sends: to the provider for all cells together, and for one cell."""

    per_minute: int
    cell_per_minute: int
    cell_per_day: int


@dataclass(frozen=True, slots=True)
class CloudCadence:
    """How often a source's schedule runs on Cloud, where every cell shares the provider's pace."""

    default: int
    least: int


@dataclass(frozen=True, slots=True)
class Provider:
    key: str
    label: str
    role: str
    url: str
    host: str
    port: int
    deployments: tuple[tuple[str, str], ...]
    reason: str | None
    interval_ms: int
    max_bytes: int
    #: The provider's own answer header that names the seconds to wait, read after `Retry-After`; "" for none.
    wait_header: str = ""
    # A source row's attributes.
    account: str = ""
    cursor: Cursor | None = None
    page_param: str = ""
    page_size: int = 0
    items: str = ""
    #: The path, inside one answer, of the account's oldest item's cursor value; "" when the provider names none.
    oldest: str = ""
    #: The URL template that answers the account's item total, on the row's own host; "" for none.
    count_url: str = ""
    #: The path of that total inside the count answer.
    count_value: str = ""
    overlap_seconds: int = 0
    max_pages: int = 0
    collection_title: str = ""
    item_schema: Mapping[str, Any] | None = None
    import_spec: Mapping[str, Any] | None = None
    #: The export import preset `{name, format, members}`, saved beside the refresh's import; None for none.
    export_spec: Mapping[str, str] | None = None
    #: The collection's declared indexes and rollups, as a manifest declares them (`collection.indexes`, `.rollups`).
    indexes: Mapping[str, Any] | None = None
    rollups: Mapping[str, Any] | None = None
    duplicates: Duplicates | None = None
    #: How a caller proves on Cloud that the account is theirs (`OWNERSHIPS`); "" for a row that is off there.
    ownership: str = ""
    #: The cadences of a schedule on Cloud; None for a row that is off there.
    cloud_cadence: CloudCadence | None = None
    #: Whether the provider ignores letter case in account names (`account_case`). Compare names with `same_account`.
    ignores_account_case: bool = False
    # A destination row's attributes.
    request: Mapping[str, str] | None = None
    item_keys: tuple[str, ...] = ()
    max_items: int = 0
    answer: Mapping[str, str] | None = None
    answer_per_second: int = 1
    #: The limits on Cloud; None for a row that is off there.
    cloud_limits: CloudLimits | None = None

    def state(self, column: str) -> str:
        return dict(self.deployments)[column]

    def same_account(self, one: Any, other: Any) -> bool:
        """Whether two account names are one account at this provider: equal, or equal but for case where it ignores it."""
        if self.ignores_account_case and isinstance(one, str) and isinstance(other, str):
            return one.lower() == other.lower()
        return one == other

    def address(self, account: str, template_url: str | None = None) -> str:
        """The row's URL for `account`, encoded into one path segment, or ValueError when it would leave the row.

        `template_url` is another of the row's templates, such as its count URL; the same host and prefix rule applies.
        """
        template_url = template_url or self.url
        built = template_url.replace("{account}", quote(account, safe=""))
        parts, template = urlsplit(built), urlsplit(template_url)
        prefix = template.path.split("{account}", 1)[0]
        # "." and ".." are the URI dot segments (RFC 3986 5.2.4): a server that normalises the path drops or climbs them.
        if account in {".", ".."} or (parts.hostname, parts.port) != (template.hostname, template.port) \
                or not parts.path.startswith(prefix) or parts.query or parts.fragment:
            raise ValueError("the account does not fit the provider's address")
        return built

    def page_url(self, account: str, bound: int | None) -> str:
        """The URL of one page of `account`: the newest items, or the oldest ones after `bound`. ValueError as `address`."""
        query = f"{self.page_param}={self.page_size}" + ("" if bound is None else f"&{self.cursor.param}={bound}")
        return f"{self.address(account)}?{query}"


def _invalid(key: str, detail: str) -> registry.RegistryError:
    return registry.RegistryError(f"INVALID_CONNECTED_SOURCE: {key}: {detail}")


def _whole(key: str, attributes: Mapping[str, Any], name: str, low: int, high: int) -> int:
    value = attributes.get(name)
    if type(value) is not int or not low <= value <= high:
        raise _invalid(key, f"{name} is a whole number from {low} to {high}")
    return value


def _text(key: str, value: Any, name: str) -> str:
    if type(value) is not str or not value.strip() or value != value.strip() or "\n" in value:
        raise _invalid(key, f"{name} is one line of text")
    return value


def _names(key: str, raw: Any, name: str, required: Sequence[str]) -> dict[str, str]:
    if not isinstance(raw, Mapping) or set(raw) != set(required):
        raise _invalid(key, f"{name} names exactly {', '.join(required)}")
    return {field: _text(key, value, f"{name}.{field}") for field, value in raw.items()}


def _row(entry: registry.Entry) -> Provider:
    key, attributes = entry.key, entry.attributes
    role = attributes.get("role")
    if role not in ROLES:
        raise _invalid(key, f"role must be one of {', '.join(ROLES)}")
    allowed = _SOURCE if role == "source" else _DESTINATION
    if unknown := set(attributes) - allowed:
        raise _invalid(key, f"remove the attribute {sorted(unknown)[0]}")
    if missing := (allowed - {"reason", "wait_header", "cloud_limits"} - _SOURCE_OPTIONAL) - set(attributes):
        raise _invalid(key, f"a {role} row names {sorted(missing)[0]}")
    if attributes["credential"] not in CREDENTIALS:
        raise _invalid(key, f"credential must be one of {', '.join(CREDENTIALS)}")
    url = attributes["url"]
    template = urlsplit(url) if type(url) is str else None
    if (
        template is None or template.scheme != "https" or not template.hostname or template.username
        or template.password or template.query or template.fragment or any(ch in url for ch in " \n")
        or url.count("{account}") != (1 if role == "source" else 0)
        or (role == "source" and "{account}" not in template.path)
    ):
        raise _invalid(key, "url is one https address on one host, with {account} once in a source row's path")
    states = attributes["deployments"]
    if not isinstance(states, Mapping) or set(states) != set(link_providers.COLUMNS) or any(
            state not in STATES for state in states.values()):
        raise _invalid(key, f"deployments names {', '.join(link_providers.COLUMNS)}, each as a quoted on or off")
    reason = attributes.get("reason")
    if reason is not None:
        _text(key, reason, "reason")
    if reason is None and any(state == "off" for state in states.values()):
        raise _invalid(key, "a row that is off in a column gives its reason")
    if "ownership" in attributes and attributes["ownership"] not in OWNERSHIPS:
        raise _invalid(key, f"ownership must be one of {', '.join(OWNERSHIPS)}")
    if "account_case" in attributes and attributes["account_case"] != CASE_IGNORED:
        raise _invalid(key, f"account_case must be {CASE_IGNORED}, or be left out")
    if role == "source" and any(_state_on_for_cloud(state, column) for column, state in states.items()):
        if "ownership" not in attributes:
            # A shared service would fetch any account a caller names: a source needs an ownership proof first.
            raise _invalid(key, "a source that is on for Cloud names its ownership")
        if "cloud_cadence_seconds" not in attributes:
            raise _invalid(key, "a source that is on for Cloud names its cloud_cadence_seconds")
    common = dict(
        key=key, label=entry.label or key, role=role, url=url, host=template.hostname, port=template.port or 443,
        deployments=tuple((column, states[column]) for column in link_providers.COLUMNS), reason=reason,
        max_bytes=_whole(key, attributes, "max_bytes", 1, MAX_ROW_BYTES),
        wait_header=_text(key, attributes["wait_header"], "wait_header") if "wait_header" in attributes else "",
    )
    if role == "source":
        return _source(key, attributes, common)
    return _destination(key, attributes, common)


def _source(key: str, attributes: Mapping[str, Any], common: dict[str, Any]) -> Provider:
    cursor = attributes["cursor"]
    if not isinstance(cursor, Mapping) or set(cursor) != {"param", "item", "field", "unit"} or cursor["unit"] not in UNITS:
        raise _invalid(key, f"cursor is {{param, item, field, unit}} with unit one of {', '.join(UNITS)}")
    raw_page = attributes["page"]
    size = raw_page.get("size") if isinstance(raw_page, Mapping) else None
    if type(size) is not int or not 1 <= size <= 10_000:
        raise _invalid(key, "page is {param, size, items, oldest?} with size a whole number from 1 to 10000")
    oldest = _text(key, raw_page["oldest"], "page.oldest") if "oldest" in raw_page else ""
    named = dict(raw_page)
    named.pop("size")
    named.pop("oldest", None)
    page = _names(key, named, "page", ("param", "items"))
    count_url, count_value = _count(key, attributes.get("count"), common["url"])
    collection = attributes["collection"]
    if not isinstance(collection, Mapping) or {"title", "item_schema"} - set(collection) or set(collection) - {
            "title", "item_schema", "indexes", "rollups"} or not isinstance(collection["item_schema"], Mapping):
        raise _invalid(key, "collection is {title, item_schema, indexes?, rollups?}")
    schema = collection["item_schema"]
    natural_key, fields = schema.get("natural_key"), schema.get("fields")
    if not isinstance(fields, Mapping) or not isinstance(natural_key, list) or not natural_key or any(
            name not in fields for name in natural_key) or cursor["field"] not in fields:
        raise _invalid(key, "collection.item_schema declares its natural key and the cursor field")
    spec = attributes["import"]
    if not isinstance(spec, Mapping) or set(spec) != {"format", "mapping"} or not isinstance(spec["mapping"], Mapping) \
            or spec["mapping"].get("rows") != "items[]":
        # The refresh keeps {"items": [...]}, oldest first (source_refresh._document).
        raise _invalid(key, "import is {format, mapping} whose mapping.rows is items[]")
    _query_shape(key, schema, collection.get("indexes"), collection.get("rollups"))
    export = _export(key, attributes.get("export"))
    if export is not None and export["name"] == key:
        raise _invalid(key, "export.name differs from the row's key, which names the refresh's own import")
    return Provider(
        **common, interval_ms=_whole(key, attributes, "interval_ms", 0, 60_000),
        account=_text(key, attributes["account"], "account"),
        cursor=Cursor(_text(key, cursor["param"], "cursor.param"), _text(key, cursor["item"], "cursor.item"),
                      _text(key, cursor["field"], "cursor.field"), UNITS[cursor["unit"]]),
        page_param=page["param"], page_size=size, items=page["items"], oldest=oldest,
        count_url=count_url, count_value=count_value,
        overlap_seconds=_whole(key, attributes, "overlap_seconds", 0, 30 * 86_400),
        max_pages=_whole(key, attributes, "max_pages", 1, 100),
        collection_title=_text(key, collection["title"], "collection.title"),
        item_schema=schema, import_spec=spec, export_spec=export,
        indexes=collection.get("indexes"), rollups=collection.get("rollups"),
        duplicates=_duplicates(key, attributes, fields), ownership=attributes.get("ownership", ""),
        cloud_cadence=_cloud_cadence(key, attributes.get("cloud_cadence_seconds")),
        ignores_account_case="account_case" in attributes,
    )


def _cloud_cadence(key: str, raw: Any) -> CloudCadence | None:
    """A source row's cadences on Cloud: the one a schedule takes when it names none, and the shortest."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or set(raw) != {"default", "least"}:
        raise _invalid(key, "cloud_cadence_seconds names exactly default, least")
    cadence = CloudCadence(*(_whole(key, raw, name, *CLOUD_CADENCE_BOUNDS) for name in ("default", "least")))
    if cadence.default < cadence.least:
        raise _invalid(key, "cloud_cadence_seconds.default is at least least")
    return cadence


def _query_shape(key: str, schema: Mapping[str, Any], indexes: Any, rollups: Any) -> None:
    """Refuse indexes or rollups that the store would refuse on the collection the row declares.

    The store's own validators run here, so a shipped row that a revise would refuse fails the pack load instead of
    every refresh.
    """
    from . import structured_collections
    from .collection_store import rollups as store_rollups
    from .query_engine.indexes import IndexDeclarationError, normalize_indexes

    try:
        normalize_indexes(schema["fields"], indexes)
        # The private parser is the one a manifest's item_schema goes through; a rollup reads its parsed fields.
        parsed = structured_collections._parse_schema(1, schema)  # noqa: SLF001
        store_rollups.normalize(parsed.fields, rollups)
    except IndexDeclarationError as error:
        raise _invalid(key, f"collection.indexes: {error.reason} at {error.at}") from error
    except structured_collections.CollectionError as error:
        raise _invalid(key, f"collection: {error}") from error


def _export(key: str, raw: Any) -> dict[str, str] | None:
    """A source row's optional export preset: its saved import's name, a JSON-rows format and the members' glob."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or set(raw) != {"name", "format", "members"} or raw["format"] not in _EXPORT_FORMATS:
        raise _invalid(key, f"export is {{name, format, members}} with format one of {', '.join(_EXPORT_FORMATS)}")
    return {"name": _text(key, raw["name"], "export.name"), "format": raw["format"],
            "members": _text(key, raw["members"], "export.members")}


def _duplicates(key: str, attributes: Mapping[str, Any], fields: Mapping[str, Any]) -> Duplicates | None:
    """A source row's optional duplicate window and the declared fields it reads and writes."""
    raw = attributes.get("duplicate_fields")
    if "duplicate_window_seconds" not in attributes and raw is None:
        return None
    window = _whole(key, attributes, "duplicate_window_seconds", 1, MAX_DUPLICATE_WINDOW_SECONDS)
    names = ("client", "recording", "text", "counted", "of")  # nosemgrep: ep-word-set -- the attribute's own keys
    if not isinstance(raw, Mapping) or set(raw) != set(names):
        raise _invalid(key, f"duplicate_fields names exactly {', '.join(names)}, beside duplicate_window_seconds")
    text = raw["text"]
    if not isinstance(text, list) or not text:
        raise _invalid(key, "duplicate_fields.text lists the fields compared when a recording is missing")
    named = [raw[name] for name in names if name != "text"] + list(text)
    if any(type(name) is not str or not isinstance(fields.get(name), Mapping) for name in named):
        raise _invalid(key, "duplicate_fields names fields that collection.item_schema declares")
    if fields[raw["counted"]].get("type") != "boolean" or fields[raw["of"]].get("type") != "string":
        raise _invalid(key, "duplicate_fields.counted is a boolean field and duplicate_fields.of a string field")
    return Duplicates(window, raw["client"], raw["recording"], tuple(text), raw["counted"], raw["of"])


def _count(key: str, raw: Any, url: str) -> tuple[str, str]:
    """A source row's optional count: its URL template, HTTPS on the host of the row's own URL, and its value path."""
    if raw is None:
        return "", ""
    if not isinstance(raw, Mapping) or set(raw) != {"url", "value"} or type(raw["url"]) is not str:
        raise _invalid(key, "count is {url, value}")
    template, own = urlsplit(raw["url"]), urlsplit(url)
    if (
        template.scheme != "https" or (template.hostname, template.port) != (own.hostname, own.port)
        or template.username or template.password or template.query or template.fragment
        or any(ch in raw["url"] for ch in " \n") or raw["url"].count("{account}") != 1
        or "{account}" not in template.path
    ):
        raise _invalid(key, "count.url is one https address on the host of url, with {account} once in its path")
    return raw["url"], _text(key, raw["value"], "count.value")


def _destination(key: str, attributes: Mapping[str, Any], common: dict[str, Any]) -> Provider:
    request = _names(key, attributes["request"], "request", ("title", "items", "destination", "description"))
    keys = attributes["item_keys"]
    if not isinstance(keys, list) or "title" not in keys or not all(type(name) is str and name for name in keys):
        raise _invalid(key, "item_keys lists the keys of a list item, title among them")
    answer = attributes["answer"]
    if not isinstance(answer, Mapping) or set(answer) != {"link", "expires_at", "unit"} or answer["unit"] not in UNITS:
        raise _invalid(key, f"answer is {{link, expires_at, unit}} with unit one of {', '.join(UNITS)}")
    limits = _cloud_limits(key, attributes.get("cloud_limits"))
    if any(_state_on_for_cloud(state, column) for column, state in common["deployments"]):
        if limits is None:
            raise _invalid(key, "a destination that is on for Cloud names its cloud_limits")
        from .cloud_list_transport import TRACK_FIELDS

        if set(keys) - set(TRACK_FIELDS):
            # A grant binds only these, so no other key could leave Cloud.
            raise _invalid(key, f"item_keys of a row that is on for Cloud are among {', '.join(TRACK_FIELDS)}")
    return Provider(
        **common, cloud_limits=limits, interval_ms=0, request=request, item_keys=tuple(keys),
        max_items=_whole(key, attributes, "max_items", 1, 10_000),
        answer={"link": _text(key, answer["link"], "answer.link"),
                "expires_at": _text(key, answer["expires_at"], "answer.expires_at")},
        answer_per_second=UNITS[answer["unit"]],
    )


def _cloud_limits(key: str, raw: Any) -> CloudLimits | None:
    """A destination row's limits on Cloud, which the platform's broker keeps."""
    if raw is None:
        return None
    names = ("per_minute", "cell_per_minute", "cell_per_day")  # nosemgrep: ep-word-set -- the attribute's own keys
    if not isinstance(raw, Mapping) or set(raw) != set(names):
        raise _invalid(key, f"cloud_limits names exactly {', '.join(names)}")
    limits = CloudLimits(*(_whole(key, raw, name, 1, 10_000) for name in names))
    if limits.cell_per_minute > min(limits.per_minute, limits.cell_per_day):
        raise _invalid(key, "cloud_limits.cell_per_minute is at most per_minute and cell_per_day")
    return limits


def _state_on_for_cloud(state: str, column: str) -> bool:
    """Whether a deployment column with `state` lets a shared service reach the provider."""
    return state == "on" and column not in _OWNER_ONLY_COLUMNS


def on_for_cloud(row: Provider, column: str) -> bool:
    """Whether the row is on for a Cloud cell of `column`; a column of a personal server never is."""
    return _state_on_for_cloud(row.state(column), column)


def through_broker() -> bool:
    """Whether this deployment reaches a provider only through the platform's broker: every column but a personal one."""
    from . import acquisition_policy

    return acquisition_policy.load_setting().column not in _OWNER_ONLY_COLUMNS


def parse(entries: Sequence[registry.Entry]) -> tuple[Provider, ...]:
    """The rows of a pack, or a RegistryError naming the first malformed row."""
    return tuple(_row(entry) for entry in entries)


@cache
def rows() -> tuple[Provider, ...]:
    """The shipped rows. A malformed shipped pack is a build defect and raises."""
    return parse(registry.pack_entries(PACK))


def provider(key: object, role: str) -> Provider | None:
    """The row of `role` whose key is `key`, or None."""
    return next((row for row in rows() if row.key == key and row.role == role), None)


def keys(role: str) -> list[str]:
    return [row.key for row in rows() if row.role == role]


def on_here(row: Provider) -> bool:
    """Whether the row is on in this deployment's column and the deployment setting leaves its host on."""
    from . import acquisition_policy

    setting = acquisition_policy.load_setting()
    if through_broker() and not os.environ.get("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL"):
        return False  # the platform has not enrolled this cell with its broker, so nothing can leave it
    return row.state(setting.column) == "on" and acquisition_policy.host_override(row.host, setting) is None


def available(row: Provider) -> None:
    """Refuse a row that is off in this deployment's column, or whose host the deployment setting turns off."""
    if not on_here(row):
        raise off(row)


def off(row: Provider) -> OpError:
    """The refusal of a provider that is off here, whether this server or the platform turned it off."""
    from .cli_ops import OpError

    return OpError("CONNECTED_SOURCE_OFF", f"{row.label} is not available on this service.",
                   row.reason or f"{row.label} is turned off here; nothing was sent.",
                   details={"committed": False, "provider": row.key})


def require_owner(vault_root: Any, row: Provider) -> None:
    """Refuse every caller but the vault's owner, before any request: each operation sends on the person's behalf."""
    from . import maintenance_jobs
    from .cli_ops import OpError

    if not maintenance_jobs.is_owner(vault_root):
        raise OpError("CONNECTED_SOURCE_OWNER_ONLY", f"Only the owner of this vault can use {row.label}.",
                      f"Ask the owner to use {row.label} from their own connection; nothing was sent.",
                      details={"committed": False, "provider": row.key})


def contract(role: str) -> dict[str, Any]:
    """The providers of `role` and whether each is on here, for `read_instructions` on the action that uses them."""
    listed = []
    for row in rows():
        if row.role != role:
            continue
        entry: dict[str, Any] = {"provider": row.key, "name": row.label, "available_here": on_here(row)}
        if entry["available_here"] and through_broker():
            # The cell cannot see the platform's switch, so the agent hears of it before it offers the provider.
            entry["condition"] = "The platform switches this provider on for each vault. A refused call sends nothing."
        if role == "source":
            entry.update({"account": row.account, "collection": row.collection_title})
            if through_broker() and row.ownership:
                entry["connect_at"] = cloud_address.HOME_URL
            if row.export_spec is not None:
                entry["export_mapping"] = row.export_spec["name"]
            if row.duplicates is not None:
                entry["duplicate_fields"] = {"counted": row.duplicates.counted, "of": row.duplicates.of}
        else:
            entry.update({"item_keys": list(row.item_keys), "max_items": row.max_items})
        listed.append(entry)
    return {"providers": listed}

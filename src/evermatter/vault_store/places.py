"""How a removal clears each place that can hold a Source's content, and how it checks that the place is empty.

OpenSpec remove-saved-source, D6. Every entry of the table registries (`store_guard`, `sidecar_registry`) and of the
state-file registry (`state_registry`) carries one of the kinds below. They are a closed set: the code branches on a
kind, never on a table or a file name. A place that only a function can clear names a step, and `STEPS` says which
function that is. A new place is therefore an entry, and the removal itself does not change.

A condition is SQL over JSON lists that the removal binds by name:

- `:free` - the removed paths, of pages and of originals, that nothing new holds. A new page at a removed path keeps
  its rows.
- `:touched` - every removed path and every page that the removal wrote again, for an index that its owner fills again.
- `:kept` - those of `:touched` that the store holds now, whose rows the owner of the index must write again.
- `:names` - the memory ids of the removed pages, and the paths in `:free`, for a text that can hold one inside it.
- `:ids` - the memory ids alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Rows:
    """The rows that `where` names go. The place is empty when the same condition finds none.

    A `behind` row holds no content: it is the mark that says the index is current, and it goes only so that the owner
    of the index reads the pages again.
    """

    where: str
    behind: bool = False


@dataclass(frozen=True, slots=True)
class Whole:
    """The file goes whole, with its journal files. With `named`, only a file that names the Source goes, and its
    owner builds it again."""

    named: bool = False


@dataclass(frozen=True, slots=True)
class Step:
    """One named step of the removal clears the place and checks it (`STEPS`)."""

    name: str


@dataclass(frozen=True, slots=True)
class Empty:
    """The place holds nothing that comes from a Source. With `keeps_name`, it keeps the Source's name."""

    reason: str
    keeps_name: bool = False


@dataclass(frozen=True, slots=True)
class Kept:
    """A copy that removal does not write again, and how the owner deletes it. Each removal lists it (`removal_stays`).

    The service makes a ``renewed`` copy again by itself, so one that is newer than the cleaning holds nothing.
    """

    reason: str
    delete: str
    renewed: bool = False


#: The kind of `Stays` for the owner's own Records.
RECORDS = "records"


@dataclass(frozen=True, slots=True)
class Stays:
    """What the place says of the Source stays. Each removal puts it on its list as an entry of this kind
    (`removal_stays`)."""

    kind: str


#: How a table is cleared. A file takes `Whole` in place of `Rows`.
Table = Rows | Step | Empty | Stays
File = Whole | Step | Empty | Kept


@dataclass(frozen=True, slots=True)
class Database:
    """A SQLite file of the state directory, with an entry for each of its tables, dependent tables first.

    With ``step``, a named step deletes the rows through the file's own writer, and ``Rows`` only checks. With
    ``vacuum``, the file is emptied and then written again without its free pages (D3).
    """

    label: str
    tables: Mapping[str, Table]
    step: str | None = None
    vacuum: bool = False


@dataclass(frozen=True, slots=True)
class Files:
    """Files of the state directory that are not databases, or whole databases that nothing reads."""

    label: str
    removal: File


def _within(values: str, *columns: str) -> str:
    return " OR ".join(f"{column} IN (SELECT value FROM json_each(:{values}))" for column in columns)


def by_path(*columns: str) -> Rows:
    """Rows of a removed page or original, while nothing new holds its path."""
    return Rows(_within("free", *columns))


def by_page(*columns: str) -> Rows:
    """Rows of an index that its owner fills again: also those of a page that the removal wrote again."""
    return Rows(_within("touched", *columns))


def naming(*columns: str) -> Rows:
    """Rows that hold a removed page's id or path inside one of these texts."""
    return Rows(" OR ".join(
        f"EXISTS (SELECT 1 FROM json_each(:names) WHERE instr({column}, value))" for column in columns
    ))


def referring(*columns: str) -> Rows:
    """Rows that hold a removed page's id inside one of these references."""
    return Rows(" OR ".join(
        f"EXISTS (SELECT 1 FROM json_each(:ids) WHERE instr({column}, value))" for column in columns
    ))


def behind(where: str) -> Rows:
    """The mark that says an index is current, once the removal took rows of a page that the store still holds."""
    return Rows(f"({where}) AND EXISTS (SELECT 1 FROM json_each(:kept))", behind=True)


EVERY_ROW = Rows("TRUE")
NO_PAGE = Empty("names no page")
SQLITE = Empty("belongs to SQLite")


@dataclass(frozen=True, slots=True)
class Work:
    """A named step: what it clears, in the owner's words, the function that does it, and the steps it waits for.

    `run` is `module:function` below this package, so that a registry entry can name code that imports the registry.
    With `keeps_name`, the place keeps the Source's name once it is clear.
    """

    label: str
    run: str
    after: tuple[str, ...] = ()
    keeps_name: bool = False


#: The steps, in the order in which a removal starts them. Each one can repeat.
STEPS: dict[str, Work] = {
    "mentions": Work("the activity log and the index pages", "removal_steps:mentions", keeps_name=True),
    "files": Work("the files in the vault folder", "removal_steps:files", after=("mentions",)),
    "imports": Work("the copies in finished imports", "removal_steps:imports"),
    "exports": Work("the exports of held edits", "removal_steps:exports"),
    "saves": Work("the saves that wait", "removal_waiting:saves"),
    "uploads": Work("the uploads that wait", "removal_waiting:uploads"),
    "links": Work("the fetches of its link", "removal_waiting:links"),
    "originals": Work("the stored originals that no other Source keeps", "removal_steps:originals"),
    "media": Work("the previews, the faces and the transcription in progress", "removal_steps:media"),
    "replicas": Work("the copies in media stores that can delete them", "removal_replicas:replicas", after=("media",)),
    "receipts": Work("the answers kept for a repeated request", "removal_steps:receipts"),
    "journals": Work("the journals and the results of recent saves", "removal_steps:journals"),
    "projections": Work("the copies that a sharing rule releases", "removal_steps:projections"),
    "embeddings": Work("the search by meaning", "removal_steps:embeddings", after=("mentions",)),
    "store": Work("the store's pages and its search index", "removal_steps:store", after=("files", "journals")),
}

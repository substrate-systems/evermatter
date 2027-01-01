"""What Python's writers make of a request to keep a text or a file, and where they put it (D12): `save_source` and
`save_evidence`.

The page of such a save is the one that `add` or `preserve` writes, so it is compared with what those writers make of the
request. Three things about them are not in the request:

- The words that the vault's registries settle: a kind, a domain, a form, the classes that a kind brings, a folder. They are
  known as they are now. Where a setting changed since the save, a reason says that they are not judged (`Settings`).
- What the bytes of a file show. The audit opens no file, so the part of a page that shows them is judged only where the
  hash of the file proves it.
- What the media worker or a citing note writes on the page later. The page as the save left it is then made again, with
  the identity that the page has now and each moment that the save can have had, and the trail of the store has the hash
  that it must have.
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import io
import re
import sqlite3
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    add,
    cli_ops,
    document_containers,
    document_forms,
    duplicates,
    evidence_title,
    kbdir,
    media_previews,
    media_processing,
    media_types,
    memory_refs,
    preserve,
    relation_review,
    schema,
    sensitivity_classes,
    source_inspection,
    source_taxonomy,
    speech_tracks,
    vault,
    vocabulary_resolution,
)
from .client_artifacts import SafeFetchError, _content_type
from .save_audit_names import (
    OTHER_FOLDER,
    OTHER_NAME,
    PLACE,
    PLACE_NUMBER,
    SETTINGS_CHANGED,
    TAKEN_NAME,
    Names,
    Places,
)
from .save_audit_pages import (
    _NO_IDENTITY,
    PYTHON_REFUSES,
    Clock,
    Page,
    Unsettled,
    Wrong,
    _stated,
    difference,
)
from .save_audit_saves import Save, made_ms
from .vault_store.write import RESETS_EVERY_LIFE
from .vocabulary.registry import RegistryError

#: A file with other bytes than the request says, one whose page the save did not write, one that the reply names as another
#: file of the call, a text that was kept as a file or a file that was not kept, a type that was lost, a second file that
#: nobody asked for, and a file or a text that the vault had already.
FILE_BYTES, FILE_PAGE, FILE_ID, FILE_KIND, FILE_TYPE_LOST, FILE_UNASKED, FILE_TWICE, TEXT_TWICE = (
    "file.hash:not_as_asked", "file.page:missing", "file.id:not_as_asked", "file:not_as_asked", "file.content_type:missing",
    "file:not_asked", "file:kept_twice", "text:kept_twice")
#: A page that changed since, whose hash at its save is not the one of the page that Python makes of the request.
PAGE_OTHER = "page:not_as_asked"
#: Why a save is not judged whose request has an argument that no rule reads.
NO_ARGUMENT_RULE = "argument_without_a_rule"
#: Why a part of a page cannot be judged: the request left the name or the type of the file to the upload, a setting of the
#: service decides on a preview, or the page shows what only the bytes of the file say.
FILE_NAME, FILE_TYPE, PREVIEW, INSPECTED = "file_name", "content_type", "preview_setting", "inspected_text"
#: Why it cannot be told whether the vault had a file or a text already: a page has it now, and nothing says since when.
KEPT_BEFORE = "kept_before"
#: Why a save is not judged whose file Python unpacks: the page names what is in it, which only its bytes say, and each file
#: in it has a page too.
UNPACKED = "unpacked_file"
#: How many seconds after its token a save can have been committed for the audit to try each of them as the moment of its
#: page. A save has much less time, and one that took longer is only judged by the moment that the page states.
_LONGEST_SAVE = 60
#: How many names `add.artifact_pair` makes of a title before it refuses the file.
_PAIRS = 50

#: What a registry or a writer raises when it refuses a request, and when it cannot read what it needs.
_REFUSED = (add.AddError, cli_ops.OpError, preserve.PreserveError, RegistryError)
_UNREADABLE = (AssertionError, LookupError, OSError, RuntimeError, TypeError, ValueError, sqlite3.Error)
_MARK = "\x00inspected\x00"


class File(NamedTuple):
    """A file that a save placed: its path, its hash as the journal of the save has it, and its length, where that is known."""

    path: str
    sha256: str
    size: int | None

    @property
    def page(self) -> str:
        """The page beside it."""
        return preserve._sidecar_path(Path(self.path), protected=False).as_posix()

    @property
    def is_unpacked(self) -> bool:
        return document_containers.is_container(self.path)


class Settings:
    """The vault's registries as they are now, and whether they are still what they were at a save."""

    def __init__(self, root: Path, is_as_it_was: bool, left: list[str]) -> None:
        self.root, self.is_as_it_was, self._left = root, is_as_it_was, left

    def word(self, make: Callable[[], Any], stated: Any, given: Any = None) -> Any:
        """What the page has to say where a registry makes one word of another: what it makes of it now, or what the page
        states, where that can have been right at the save.

        ``given`` is the word of the request: a page that states it is not blamed, because a registry that was put back can
        look older than the save.
        """
        is_known, word = False, given
        try:
            is_known, word = True, make()
        except _REFUSED:
            if given is not None and self.is_as_it_was and stated != given:
                raise Wrong(PYTHON_REFUSES) from None
        except _UNREADABLE:
            pass
        if is_known and (word == stated or (self.is_as_it_was and stated != given)):
            return word
        self._left.append("header")
        return word if given and not stated else stated

    def source(self, args: Mapping[str, Any], content: str) -> add.PreparedSourceMetadata | None:
        """The kind, the domain, the folder and the name that the writer of a source gives it, or None where that is not known."""
        def prepared(domain: str | None) -> add.PreparedSourceMetadata:
            kind = add.capture_kind(self.root, args.get("source_kind"), unattended=True)
            return add.prepare_source_metadata(
                self.root, schema.load_source_schema(self.root), content=content, title=args["title"], source_type=kind,
                domain=domain, url=args.get("url"))

        try:
            return prepared(args.get("domain"))
        except _REFUSED:
            # A domain can be refused for a folder that the vault has only since the save.
            try:
                prepared(None)
            except _REFUSED:
                if self.is_as_it_was:
                    raise Wrong(PYTHON_REFUSES) from None
        except _UNREADABLE:
            pass
        return None

    def leaving(self, left: list[str]) -> Settings:
        """The same settings, with another list for what they leave unsettled."""
        return Settings(self.root, self.is_as_it_was, left)


def as_asked(args: Mapping[str, Any], *required: str) -> dict[str, Any]:
    """The arguments of a request with the line ends that the writers give them. Python refuses one without the ``required``."""
    if not all(isinstance(args.get(name), str) for name in required):
        raise Unsettled("request_form")
    return {name: vault.markdown_lf(value) if isinstance(value, str) else value for name, value in args.items()}


def is_open(args: Mapping[str, Any], file: File | None) -> bool:
    """Whether the audit cannot make the page of a request to the byte: Python keeps the line ends of a text in the page of a
    source, and the store knows no length of a file that went away."""
    return any("\r" in value for value in args.values() if isinstance(value, str)) or file is not None and file.size is None


def handle_of(args: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The one file that a request hands over, or None. A call of several is one save for each of them."""
    files = args.get("files") or ()
    if len(files) > 1 or not all(isinstance(each, Mapping) for each in files):
        raise Unsettled("request_form")
    return files[0] if files else None


# --- the page ---------------------------------------------------------------------------------


def source_pages(
    now: Page, args: Mapping[str, Any], file: File | None, said: Mapping[str, Any], prepared: add.PreparedSourceMetadata | None,
    settings: Settings, clock: Clock, left: list[str],
) -> list[str]:
    """The pages that `add` can have made of the request for a source, the one by the settings of today first. What the
    request leaves open is as in ``now``, or as the reply ``said`` it of the file."""
    values, domain = now.values, args.get("domain")
    classes = prepared.kind.sensitivity if prepared is not None else ()
    page = functools.partial(
        add._render_source, title=args["title"], date_iso=clock.stamp(now, "captured"), url=args.get("url"),
        source_type=settings.word(lambda: _known(prepared).kind.key, values.get("source_type"), args.get("source_kind")),
        tags=add._clean_tags(args.get("tags")), why_captured=args.get("why"), content=source_text(args, file, now, left),
        exomem_id=_identity(now), projects=list(dict.fromkeys(args.get("projects") or ())),
        domain=settings.word(lambda: _known(prepared).domain_resolution.key, values.get("domain"), domain) if domain else None,
        document_form=settings.word(
            lambda: document_forms.plan(settings.root, args["document_form"]).key, values.get("document_form"),
            args["document_form"]) if (args.get("document_form") or "").strip() else None,
        sensitivity=_classes(now, classes, settings))
    if file is None:
        return [page()]
    handle = handle_of(args) or {}
    return _with_choices(page(
        artifact_name=source_name(handle, now, left), artifact_rel=file.path, artifact_digest=file.sha256,
        artifact_size=_size(file, now), artifact_content_type=type_of(
            handle, said.get("content_type", values.get("original_content_type")), left),
    ), handle, file)


def source_text(args: Mapping[str, Any], file: File | None, now: Page, left: list[str]) -> str:
    """The text of a source: the one that was sent, without what Python never keeps, or the lines that describe its file."""
    if file is None:
        return preserve.redact_capture_text(content=args.get("content") or "")[0] or ""
    return add._describe_artifact(source_name(handle_of(args) or {}, now, left), file.sha256, _size(file, now))


def source_name(handle: Mapping[str, Any], now: Page, left: list[str]) -> str:
    """The name that the file of a source came with. The upload has one of its own, which counts where the request has none."""
    if given := str(handle.get("file_name") or "").strip():
        return preserve._sanitize_filename(given)
    left.append(FILE_NAME)
    return str(now.values.get("original_filename") or "")


def type_of(handle: Mapping[str, Any], stated: Any, left: list[str]) -> str | None:
    """The type of the file, as the page or the reply has to state it. The type that the upload was sent with comes before
    the one of the request, and only the service knew it."""
    try:
        given = _content_type(handle.get("mime_type"))
    except SafeFetchError:
        raise Wrong(PYTHON_REFUSES) from None
    if stated is None or stated == given:
        return given
    left.append(FILE_TYPE)
    return str(stated)


def evidence_pages(
    now: Page, args: Mapping[str, Any], file: File, text: str | None, settings: Settings, clock: Clock, left: list[str],
) -> list[str]:
    """The pages that `preserve` can have made of the request for evidence, the one by the settings of today first. ``text``
    is the one that was sent, or None for a file. What the request leaves open is as in ``now``."""
    *_, scope, category, name = ["", "", *file.path.split("/")]
    description, handle = preserve.redact_capture_text(description=args.get("description"))[1], handle_of(args) or {}
    try:
        title = evidence_title.capture_title(args.get("title"), description)
    except ValueError:
        raise Wrong(PYTHON_REFUSES) from None
    media, stated, size = media_types.media_type_for(name), now.values.get("topics"), _size(file, now)
    topics = settings.word(
        lambda: preserve.resolve_domain(settings.root, args["domain"])[0], stated, [args["domain"]]) if args.get("domain") else ()
    is_stub = media is not None and text is None

    def rendered(inspection: source_inspection.Inspection | None) -> str:
        def default() -> Sequence[str]:
            kind = source_taxonomy.load_taxonomy(settings.root).kinds.get(preserve._sidecar_kind(inspection))
            return kind.sensitivity if kind else ()

        page = preserve._render_sidecar(
            artifact_name=name, scope=scope, category=category, date_iso=clock.stamp(now, "captured"),
            description=(description or "").strip() or None, media_type=media, evidence_file=file.path if media else None,
            extracted_by="pending" if is_stub else None, binary_sha256=None if is_stub else file.sha256,
            binary_size=None if is_stub else size, governance_artifact_path=file.path, governance_artifact_sha256=file.sha256,
            governance_artifact_size=size, tree="Evidence", inspection=inspection, sensitivity=_classes(now, default, settings),
            title=preserve.redacted_title(title)[0] if title else None, topics=topics)
        # The writer draws an identity for each page that it makes.
        return page.replace(_identity(Page.of(page)), _identity(now), 1)

    if text is not None:
        kept = text.encode()
        page = rendered(source_inspection.inspect_source(io.BytesIO(kept), filename=name, size=len(kept)))
    else:
        page = _with_shown(rendered, now, file, left)
    if is_stub:
        page = media_processing.render_pending_page(
            page, relative_path=file.path, original_filename=name, sha256=file.sha256, size=size)
    return _with_choices(page, handle, file)


def _with_shown(
    rendered: Callable[[source_inspection.Inspection | None], str], now: Page, file: File, left: list[str],
) -> str:
    """The page of a file, with what it shows of the file as in ``now``."""
    ending = Path(file.path).suffix.lower()
    is_data = source_inspection.is_dataset_name(file.path)
    if not is_data and ending not in source_inspection.LITERAL_SUFFIXES:
        return rendered(None)
    values, rows = now.values, now.values.get("rows")
    page = rendered(source_inspection.Inspection(
        str(values.get("inspection_status") or ""), _MARK, str(values.get("format") or ending[1:]) if is_data else None,
        rows if type(rows) is int else None))
    before, _, after = Page.of(page).below.partition(_MARK)
    shown = now.below[len(before):len(now.below) - len(after)] if len(now.below) > len(before) + len(after) else ""
    # A short file that is no data stands whole between two marks, and its hash proves it.
    whole = re.fullmatch(r"(`{3,})text\n(.*)\n\1", shown, re.DOTALL)
    if is_data or whole is None or hashlib.sha256(whole[2].encode()).hexdigest() != file.sha256:
        left.append(INSPECTED)
    else:
        page = rendered(source_inspection.Inspection("ready", _MARK))
    return page.replace(_MARK, shown)


def _with_choices(page: str, handle: Mapping[str, Any], file: File) -> list[str]:
    """``page`` with how to listen to its file, as the request says it, and with a request for a preview or without one, which a
    setting of the service decides: the one of today first."""
    try:
        tracks = None if handle.get("tracks") is None else speech_tracks.declaration(handle["tracks"])
    except ValueError:
        raise Wrong(PYTHON_REFUSES) from None
    page = preserve.set_speech_tracks_pin(preserve.set_diarize_pin(page, handle.get("diarize")), tracks)
    today = media_previews.stamp_intent(page, file.path, file.sha256)
    if not media_previews.supports(file.path):
        return [today]
    other = page if today != page else preserve._set_frontmatter_field(page, media_previews._INTENT_DIGEST, f'"{file.sha256}"')
    return [today, other]


def _identity(page: Page) -> str:
    return memory_refs.read_identity(page.values).id or _NO_IDENTITY


def _known(prepared: add.PreparedSourceMetadata | None) -> add.PreparedSourceMetadata:
    if prepared is None:
        raise ValueError("the registries of the vault do not say it any more")
    return prepared


def _size(file: File, now: Page) -> int:
    """The length of ``file``, or the one that its page states where the store does not have it any more."""
    if file.size is not None:
        return file.size
    stated = re.search(r"^\s*(?:binary_size|artifact_size): (\d+)$", now.header or "", re.MULTILINE)
    return int(stated[1]) if stated else 0


def _classes(now: Page, default: Sequence[str] | Callable[[], Sequence[str]], settings: Settings) -> tuple[str, ...]:
    """The classes that a page has by its kind: the core takes no request that names one."""
    stated = now.values.get(sensitivity_classes.FIELD)
    return tuple(settings.word(
        lambda: sensitivity_classes.classify_capture(
            settings.root, None, kind_default=default() if callable(default) else default).classes,
        tuple(map(str, stated)) if isinstance(stated, list) else ()))


# --- the place --------------------------------------------------------------------------------


class FilePlaces:
    """Where Python's writers put a source or evidence."""

    def __init__(self, conn: sqlite3.Connection, names: Names, places: Places) -> None:
        self._conn, self._names, self._places = conn, names, places

    def are_settings_as_they_were(self, revision: int | None, at: float | None) -> bool:
        """Whether no setting that names a place or a word changed since ``revision``. A vault that went over to another
        layout, or that was in file mode for a time, has a row of its own for that. Many a note writes a record of its links
        beside the settings, which is none."""
        return self._places._is_as_it_was(revision, at, records=kbdir.managed_join("/".join(relation_review.REVIEW_FOLDER))) and self._conn.execute(
            f"SELECT 1 FROM store_audit WHERE {RESETS_EVERY_LIFE} AND revision > ? LIMIT 1", (revision,)).fetchone() is None  # noqa: S608

    def was_taken(self, save: Save, file: File | None, revision: int) -> bool:
        """Whether something stood where ``save`` wrote its page or placed its ``file``. Python writes over neither.

        The journal of the save has each page that it replaced, also in a store that took over a vault and has no trail of its
        pages. No journal names a file that gave way, because Python itself places the file of the core, and only under a name
        that nothing has (`save_place`). So a file is only looked for in the trail and in the rows of the store.
        """
        return save.path in save.replaced or bool(self._names.stood(str(save.path), revision)) or (
            file is not None and self._had_the_file(file.path, revision))

    def _had_the_file(self, path: str, revision: int) -> bool:
        """Whether the store had a file at ``path`` just before ``revision``. It does not know each file of the disk, so no
        answer of it says that a name was free."""
        held = self._conn.execute("SELECT revision FROM store_binaries WHERE path = ?", (path,)).fetchone()
        return held is not None and held[0] < revision or bool(self._names.stood(path, revision))

    def of_source(
        self, save: Save, file: File | None, endings: Sequence[str], revision: int, title: str,
        prepared: add.PreparedSourceMetadata | None, settings: Settings, clock: Clock, left: list[str],
    ) -> Iterator[str]:
        """What is wrong with the place of the source of ``save``: of its page, or of the ``file`` beside that, whose name has
        one of the ``endings``."""
        if self.was_taken(save, file, revision):
            yield TAKEN_NAME
        if prepared is None:
            left.append(PLACE)
            return
        page = str(save.path)
        folder, _, name = (page if file is None else file.path).rpartition("/")
        wrong = []
        if folder != (wanted := kbdir.managed_join("/".join(prepared.segments))):
            if vault.vault_name_key(folder) == vault.vault_name_key(wanted) or _is_of_its_domain(folder, prepared):
                left.append(PLACE)  # a folder of the vault can have another spelling
            else:
                wrong.append(OTHER_FOLDER)
        prefix = f"{clock.right_day(name[:10])}-"
        endings = [each for each in endings if name.endswith(each)]

        def named(words: str, style: str) -> str | None:
            """What is wrong with the name if the writer made ``words`` of the title in that ``style``, or why that cannot be
            told."""
            verdicts = [
                self._places.of_a_name(folder, name.removesuffix(each), [(f"{prefix}{words}", prefix)], revision, page, style=style)
                if file is None else self._of_a_pair(folder, name.removesuffix(each), each, f"{prefix}{words}", revision, page)
                for each in endings]
            return next((verdict for verdict in verdicts if verdict != OTHER_NAME), OTHER_NAME)

        if not endings or not name.startswith(prefix):
            yield OTHER_NAME
        else:
            verdict = named(prepared.filename_slug, vault.derived_filename_style(self._places._root, dated=True)[0])
            if verdict == TAKEN_NAME:
                yield verdict
            elif verdict == OTHER_NAME and all(named(*each) == OTHER_NAME for each in _in_each_style(title)):
                wrong.append(verdict)
            elif verdict is not None:  # a number, or a name in the style that the service was not set to
                left.append(PLACE if verdict == OTHER_NAME else verdict)
        if wrong and not settings.is_as_it_was:
            left.append(SETTINGS_CHANGED)
        else:
            yield from wrong

    def _of_a_pair(self, folder: str, stem: str, ending: str, first: str, revision: int, page: str) -> str | None:
        """What is wrong with the name ``stem`` of a file whose title gives it the name ``first``, or why that cannot be told.

        `add.artifact_pair` needs a name that is free for the file and for the page beside it. It numbers the name until no
        file has it. Where a page has the one beside it, it puts a number behind ``first`` and begins again. So a name can end
        in two numbers. Each step is made again here with what the store says of that moment. A name that these steps do not
        reach can be right too, because the disk can have had a file that the store does not know.
        """
        def name_of(attempt: int, number: int) -> str:
            seed = first if attempt == 1 else f"{first}-{attempt}"
            return seed if number == 1 else vault.numbered_stem(seed, number, ending)

        attempt = number = 1
        while (name := name_of(attempt, number)) != stem:
            if self._had_the_file(f"{folder}/{name}{ending}", revision):
                number += 1
            elif attempt < _PAIRS and self._names.in_the_way(folder, f"{name}{ending}", revision, page):
                attempt, number = attempt + 1, 1
            else:
                break
        is_reached, last = name == stem, re.search(r"-(\d+)$", stem)
        if not is_reached and (last is None or all(name_of(each, int(last[1])) != stem for each in range(1, _PAIRS + 1))):
            return OTHER_NAME
        taken = self._names.in_the_way(folder, f"{stem}{ending}", revision, page)
        return TAKEN_NAME if taken else None if is_reached and taken is False else PLACE_NUMBER

    def of_evidence(
        self, save: Save, file: File, args: Mapping[str, Any], given: str, revision: int, settings: Settings, left: list[str],
    ) -> Iterator[str]:
        """What is wrong with the place of the ``file`` that the request keeps as evidence under the name ``given``."""
        *tree, scope, category, name = ["", "", *file.path.split("/")]
        folder, base = "/".join(filter(None, tree)), kbdir.managed_join("Evidence")
        if folder != base:
            if not settings.is_as_it_was:
                left.append(SETTINGS_CHANGED)
            elif vault.vault_name_key(folder) == vault.vault_name_key(base):
                left.append(PLACE)
            else:
                yield OTHER_FOLDER
        for stands, asked in ((scope, args["scope"]), (category, args["category"])):
            if vault.folder_lookalike_key(stands) != vault.folder_lookalike_key(asked):
                yield OTHER_FOLDER
                break
            if self._has_a_twin(folder, stands, revision) if stands == asked else not self._had_a_file(f"{folder}/{stands}", revision):
                left.append(PLACE)  # the writer takes the spelling of a folder that was there, which only the disk knows
            folder = f"{folder}/{stands}"
        if name != given:
            yield OTHER_NAME
        if self.was_taken(save, file, revision):
            yield TAKEN_NAME

    @functools.cached_property
    def _folders(self) -> dict[str, int]:
        """The folders of evidence, each with the first revision at which the store is known to have had a file in it."""
        base, found = kbdir.managed_join("Evidence"), {}
        for path, revision in self._conn.execute(" UNION ALL ".join(
                f"SELECT path, revision FROM {table} WHERE path > :low AND path < :high"  # noqa: S608
                for table in ("store_audit", "store_pages", "store_binaries")), {"low": f"{base}/", "high": f"{base}0"}):
            folder = path.rpartition("/")[0]
            while folder.startswith(f"{base}/"):
                found[folder] = min(revision, found.get(folder, revision))
                folder = folder.rpartition("/")[0]
        return found

    def _had_a_file(self, folder: str, revision: int) -> bool:
        return self._folders.get(folder, revision) < revision

    def _has_a_twin(self, above: str, name: str, revision: int) -> bool:
        """Whether the writer can have taken another folder in ``above`` for ``name``, which was not there yet."""
        key = vault.folder_lookalike_key(name)
        return not self._had_a_file(f"{above}/{name}", revision) and any(
            each.rpartition("/")[0] == above and vault.folder_lookalike_key(each.rpartition("/")[2]) == key
            for each, first in self._folders.items() if first < revision)


def _is_of_its_domain(folder: str, prepared: add.PreparedSourceMetadata) -> bool:
    """Whether ``folder`` can be the one that the vault had for the domain of a source: it took a folder that was there for it."""
    binding, (*above, _) = prepared.domain_binding, prepared.segments
    if binding is None or binding.flat or folder.rpartition("/")[0] != kbdir.managed_join("/".join(above)):
        return False
    known = prepared.taxonomy.domains.get(binding.domain.key)
    return vocabulary_resolution._names_domain(
        folder.rpartition("/")[2], binding.domain.key, binding.domain.path_label, known.aliases if known is not None else ())


def _endings_of(name: str) -> list[str]:
    """Each ending that `add.source_artifact_suffix` can have given ``name``, where nobody says how the file was called."""
    last = name[name.rfind("."):] if "." in name else ""
    return [each for each in dict.fromkeys((add.stored_artifact_suffix(".md"), last, "")) if name.endswith(each)]


def _in_each_style(title: str) -> Iterator[tuple[str, str]]:
    """The names that a title gives a page in each style that a vault or a service can be set to, with that style."""
    yield vault.slugify_with_truncation_check(title)[0], "slug"
    if (fitted := vault.title_filename(title)) is not None:
        yield fitted[0], "title"


# --- the rules --------------------------------------------------------------------------------


class KeptFiles:
    """Judges the saves that keep a text or a file. Where a save has a file, its page is the one beside that file."""

    def __init__(
        self, conn: sqlite3.Connection, names: Names, places: Places, left: Callable[..., str | None],
        proves: Callable[[str, str, int], bool], committed: Callable[[str | None, int | None], float | None],
    ) -> None:
        self._conn, self._names, self._left, self._proves, self._committed = conn, names, left, proves, committed
        self._root, self._places = places._root, FilePlaces(conn, names, places)

    def file_of(self, save: Save, revision: int | None) -> File | None:
        """The file that ``save`` placed, by the path of it or of the page beside it, or None for a save that has none."""
        if save.path is None or save.is_row and not save.originals:  # a file whose page is missing wrote no page either
            return None
        # The trail has an index by path, and none that leads from a revision to its rows.
        placed = {path: row[0] for path in (save.path, save.path.removesuffix(".md"), *preserve.markdown_originals(save.path)) if (
            row := self._conn.execute(
                "SELECT sha256 FROM store_audit WHERE path = ? AND revision = ? AND sha256 IS NOT NULL", (path, revision)).fetchone())}
        for path, sha256 in {**placed, **save.originals}.items():
            page = File(path, sha256, None).page
            if save.path in (path, page) and (path in save.originals or path not in save.wrote and page in save.wrote):
                # Files with one hash have one length.
                held = self._conn.execute("SELECT size FROM store_binaries WHERE sha256 = ? LIMIT 1", (sha256,)).fetchone()
                return File(path, sha256, held and held[0])
        return None

    def source(
        self, save: Save, args: Mapping[str, Any], left: list[str], _earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        sent, handle, file = args.get("content") or "", handle_of(args), self.file_of(save, revision)
        is_to_the_byte, args = not is_open(args, file), as_asked(args, "title")
        options = dict(args.get("options") or {})
        expected = options.pop("expected_sha256", None)
        if any(value is not None for value in options.values()):
            raise Unsettled(NO_ARGUMENT_RULE)
        if revision is None:
            raise Unsettled("changed_since")
        if (handle is None) != (file is None):
            yield FILE_KIND
            return
        text = "a file"
        if file is None:
            text = source_text(args, None, Page(None, ""), left)
            if expected is not None and expected not in _hashes_of(sent):
                yield FILE_BYTES
            yield from self._text_kept_twice(save, preserve.redact_capture_text(content=sent)[0] or "", revision, left)
        else:
            yield from _wrong_bytes(save, handle, file, expected)
            yield from self._kept_twice(file, "Sources", revision, left)
        clock, settings = self._clock_and_settings(save, revision, left)
        prepared = settings.source(args, text)
        now, wrong = self._compared(save, revision, is_to_the_byte, lambda now, left: source_pages(
            now, args, file, _reply_of(save), prepared, settings.leaving(left), clock, left), clock, settings, left)
        yield from wrong or ()
        endings = [".md"]
        if file is not None:  # the page can say how the file was called, but only the page as the save left it
            name = source_name(handle, now or Page(None, ""), [])
            endings = [add.source_artifact_suffix(name)] if name else _endings_of(file.path.rpartition("/")[2])
        yield from self._places.of_source(save, file, endings, revision, args["title"], prepared, settings, clock, left)
        if wrong is None:
            raise Unsettled("changed_since")

    def evidence(
        self, save: Save, args: Mapping[str, Any], left: list[str], _earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        text, handle, file = args.get("text"), handle_of(args), self.file_of(save, revision)
        is_to_the_byte = not is_open(args, file)
        args = as_asked(args, "scope", "category", *(() if text is None else ("name",)))
        if (handle is None) == (text is None) or (text is None and args.get("name") is not None):
            raise Unsettled("request_form")
        if revision is None:
            raise Unsettled("changed_since")
        if file is None:
            yield FILE_KIND
            return
        expected, given = None, args.get("name")
        if text is not None:  # with the line ends that it was sent with
            text = preserve.redact_capture_text(content=text)[0] or ""
            expected, file = hashlib.sha256(text.encode()).hexdigest(), file._replace(size=len(text.encode()))
        elif not (given := str(handle.get("file_name") or "").strip()):
            left.append(FILE_NAME)
        yield from _wrong_bytes(save, handle, file, expected)
        yield from self._kept_twice(file, "Evidence", revision, left)
        stated = _reply_of(save).get("content_type")
        if handle is not None and type_of(handle, stated, left) != stated:
            yield FILE_TYPE_LOST
        clock, settings = self._clock_and_settings(save, revision, left)
        yield from self._places.of_evidence(
            save, file, args, preserve._sanitize_filename(given) if given else file.path.rpartition("/")[2], revision, settings, left)
        _, wrong = self._compared(save, revision, is_to_the_byte, lambda now, left: evidence_pages(
            now, args, file, text, settings.leaving(left), clock, left), clock, settings, left)
        if wrong is None:
            raise Unsettled("changed_since")
        yield from wrong

    def _kept_twice(self, file: File, tree: str, revision: int, left: list[str]) -> Iterator[str]:
        """What is wrong if a file with the same bytes and a page stood in ``tree`` before the save. The core hands every such
        call back (`is_new` in `source/evidence.rs`), and Python answers it with that page. Python stores the bytes again where
        that page was replaced or cannot be read, so a core that takes these calls too needs them left out here.

        A store that took over a vault does not know since when a page stands that changed since the save.
        """
        base = kbdir.managed_join(tree)
        stood = {self._names.stood(File(path, file.sha256, None).page, revision) for (path,) in self._conn.execute(
            "SELECT path FROM store_binaries WHERE sha256 = ? AND revision < ? AND path > ? AND path < ?",
            (file.sha256, revision, f"{base}/", f"{base}0"))}
        if True in stood:
            yield FILE_TWICE
        elif None in stood:
            left.append(KEPT_BEFORE)

    def _text_kept_twice(self, save: Save, text: str, revision: int, left: list[str]) -> Iterator[str]:
        """What is wrong if another source had the ``text`` of ``save`` before it. Both writers compare it with the line ends that
        it was sent with, so the same words with others are another text. The core hands every such call back (`SAME_TEXT` in
        `source/original.rs`), and Python answers it with that source (`add._reused_capture`). As for a file, Python stores the
        text again where a correction replaced that source.

        The catalogue names the pages that have the text now. One that nobody changed since the save had it then. One that did
        change can have had another text. Where the trail does not say that it stood, it came later if it states a later moment.
        """
        sha256, own = duplicates.text_payload_sha256(text), memory_refs.canonical_id(_reply_of(save).get("ref"))
        found, committed = set(), self._committed(save.path, revision)
        for path, at, body in self._conn.execute(
                "SELECT path, s.revision, s.body FROM pages AS p JOIN store_pages AS s USING (path) "
                "WHERE p.payload_hash = ? AND path != ?", (sha256, save.path)):
            held = duplicates.derive_page_payload(path, bytes(body))
            if held is None or held.lane != duplicates.SOURCES or held.protected or memory_refs.canonical_id(held.ref) in (None, own):
                continue  # the page of the save itself can have moved
            if at < revision:
                found.add(held.sha256 == sha256)
            elif (stood := self._names.stood(path, revision)) or stood is None and not _is_from(
                    Page.of(bytes(body).decode()), committed):
                found.add(None)
        if True in found:
            yield TEXT_TWICE
        elif None in found:
            left.append(KEPT_BEFORE)

    def _clock_and_settings(self, save: Save, revision: int, left: list[str]) -> tuple[Clock, Settings]:
        clock = Clock(self._committed(save.path, revision), left)
        return clock, Settings(self._root, self._places.are_settings_as_they_were(revision, clock.at), left)

    def _compared(
        self, save: Save, revision: int, is_to_the_byte: bool, pages: Callable[[Page, list[str]], list[str]], clock: Clock,
        settings: Settings, left: list[str],
    ) -> tuple[Page | None, list[str] | None]:
        """The page as ``save`` left it, or None where nothing proves that one, and what sets it apart from the nearest of
        ``pages``, or None where that cannot be told.

        A page that changed since is made again: it was right if the store's trail has the hash of what the writer makes at the
        moment that the page states, or at another one that the save can have had, because a person can have changed that. It
        was wrong if the trail has another hash for each of them, while all that the writer needs is known (`_is_known`) and
        ``is_to_the_byte``.
        """
        if (text := self._left(save.path, revision)) is not None:
            now = Page.after(vault.markdown_lf(text))
            if "\r" in text:
                left.append("line_ends")
            made = pages(now, left)
            page = next((each for each in made if each == now.whole), made[0])
            if len({*made}) > 1:  # the setting of today does not say what the one of the save was
                left.append(PREVIEW)
            return now, [*difference(page, now.whole)]
        if self._conn.execute(
                "SELECT 1 FROM store_audit WHERE path = ? AND revision = ?", (save.path, revision)).fetchone() is None:
            return None, [FILE_PAGE]
        wrong, moments = None, _moments(save, clock)
        for now in self._later(save):
            open_parts: list[str] = []
            for each in (now, *(_captured_at(now, moment) for moment in moments)):
                open_parts.clear()
                try:
                    made = pages(each, open_parts)
                except (Unsettled, Wrong):  # it says too little of what the save left
                    break
                proved = next((page for page in made if self._proves(page, str(save.path), revision)), None)
                if proved is not None:
                    left.extend([*open_parts, *([PREVIEW] if len({*made}) > 1 else [])])
                    return now, []
            else:
                if is_to_the_byte and self._is_known(save, now, clock, moments, settings, open_parts):
                    wrong = [PAGE_OTHER]
        return None, wrong

    def _is_known(
        self, save: Save, now: Page, clock: Clock, moments: Collection[str], settings: Settings, open_parts: list[str],
    ) -> bool:
        """Whether the page ``now``, which changed since ``save``, still has the identity that the save gave it and one of the
        ``moments`` that the save can have had, and nothing else is open that a writer needs to make that page. Any other
        moment is one that a person set, or the one of a clock that was put back."""
        said = _reply_of(save)
        identity = memory_refs.canonical_id(said.get("ref"))
        if not settings.is_as_it_was or identity is None or identity != _identity(now) or clock.stamp(now, "captured") not in moments:
            return False
        # The reply states the type of the file, which the page may have lost since.
        return {*open_parts} <= ({FILE_TYPE} if "content_type" in said else set())

    def _later(self, save: Save) -> Iterator[Page]:
        """The page of ``save`` as it stands now, wherever it went."""
        identity = memory_refs.canonical_id(_reply_of(save).get("ref"))
        for path in dict.fromkeys((self._names.by_identity.get(identity or ""), save.path)):
            held = self._conn.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()
            if held is not None:
                yield Page.of(vault.markdown_lf(held[0].decode("utf-8")))


def _reply_of(save: Save) -> Mapping[str, Any]:
    """What the reply of ``save`` says of its one file or text."""
    files, source = save.leaf.get("files"), save.leaf.get("source")
    if isinstance(files, list) and files and isinstance(files[0], Mapping):
        return files[0]
    return source if isinstance(source, Mapping) else save.leaf


def _moments(save: Save, clock: Clock) -> list[str]:
    """Each second in which a writer can have made the page of ``save``: from its token on, and until its commit."""
    first = made_ms(save.token) // 1000
    if clock.at is None or not first <= clock.at + 1 <= first + _LONGEST_SAVE:
        return []
    return [dt.datetime.fromtimestamp(each, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ") for each in range(first, int(clock.at) + 2)]


def _captured_at(page: Page, moment: str) -> Page:
    """``page`` with another ``moment`` in the place of the one that it states."""
    return replace(page, header=page.header and re.sub(r"(?m)^captured: .*$", f"captured: {moment}", page.header, count=1))


def _is_from(page: Page, moment: float | None) -> bool:
    """Whether ``page`` states that it was made at ``moment`` or later."""
    stated = _stated(page, "captured", dt.datetime)
    return None not in (stated, moment) and dt.datetime.fromisoformat(stated).timestamp() >= moment


def _hashes_of(text: str) -> set[str]:
    """The hashes that ``text`` can have been sent with: with its own line ends, and with those that the writers give it."""
    return {hashlib.sha256(each.encode()).hexdigest() for each in (text, vault.markdown_lf(text))}


def _wrong_bytes(save: Save, handle: Mapping[str, Any] | None, file: File, expected: str | None) -> Iterator[str]:
    """What is wrong with the file that ``save`` kept, by its request, its journal, its reply and the store's row of it."""
    said = _reply_of(save)
    if any(each not in (None, file.sha256) for each in (expected, said.get("hash"))) or None not in (
            file.size, said.get("size")) and said["size"] != file.size:
        yield FILE_BYTES
    if handle is not None and handle.get("file_id") is not None and said.get("file_id") != str(handle["file_id"]).strip():
        yield FILE_ID

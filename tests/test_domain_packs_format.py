"""Pack format 1: a folder or a zip reads into one validated pack, and every refusal says what to change."""

from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from evermatter.domain_packs import format as pack_format
from evermatter.domain_packs import yaml_text
from evermatter.domain_packs.errors import PackError

FIXTURES = Path(__file__).parent / "pack_fixtures/reading-list"


def files_of(version: str = "v1") -> dict[str, bytes]:
    root = FIXTURES / version
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def zipped(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def edited(files: dict[str, bytes], name: str, old: str, new: str) -> dict[str, bytes]:
    text = files[name].decode()
    assert old in text, f"{old!r} is not in {name}"
    return {**files, name: text.replace(old, new, 1).encode()}


def refused(files: dict[str, bytes]) -> PackError:
    with pytest.raises(PackError) as error:
        pack_format.parse(files)
    return error.value


# --- a good pack -----------------------------------------------------------------------------------------------------


def test_a_folder_and_a_zip_of_the_same_pack_read_to_the_same_digest():
    from_folder = pack_format.read_folder(FIXTURES / "v1")
    from_zip = pack_format.read_zip(zipped(files_of("v1")))

    assert from_folder.digest == from_zip.digest
    assert [part.id for part in from_folder.parts] == ["books", "sessions", "opinions", "reading", "relations"]
    assert from_folder.part("sessions").references == ("books",)
    assert from_folder.part("sessions").method == "reading"
    assert from_folder.part("books").links == ("sessions", "opinions")
    assert from_folder.capabilities[0].used_by == ("reading",)


def test_a_new_version_reads_to_another_digest():
    assert pack_format.read_folder(FIXTURES / "v1").digest != pack_format.read_folder(FIXTURES / "v2").digest


# --- pack.yaml -------------------------------------------------------------------------------------------------------


def test_a_pack_without_its_manifest_names_the_file_to_add():
    files = files_of()
    del files["pack.yaml"]

    error = refused(files)

    assert error.code == "PACK_MANIFEST_INVALID" and "pack.yaml" in error.fix


def test_an_unknown_key_is_refused_so_a_pack_never_relies_on_a_field_this_release_ignores():
    error = refused(edited(files_of(), "pack.yaml", "title: Reading list", "title: Reading list\nrequires: [x]"))

    assert error.code == "PACK_MANIFEST_INVALID" and "'requires'" in error.reason and error.fix.startswith("Remove 'requires'")


def test_a_missing_required_key_is_named():
    error = refused(edited(files_of(), "pack.yaml", "version: 1.0.0\n", ""))

    assert error.code == "PACK_MANIFEST_INVALID" and "'version'" in error.reason


def test_another_pack_format_is_refused_with_the_one_to_write():
    error = refused(edited(files_of(), "pack.yaml", "pack_format: 1", "pack_format: 2"))

    assert error.code == "PACK_FORMAT_UNSUPPORTED" and "pack_format: 1" in error.fix


@pytest.mark.parametrize("version", ["one", "01.2.3", "1.2.3-01", "1.2.3-rc..1", "1.2.3+build.", "1.２.3"])
def test_a_version_that_is_not_semantic_is_refused(version):
    error = refused(edited(files_of(), "pack.yaml", "version: 1.0.0", f"version: {version}"))

    assert error.code == "PACK_MANIFEST_INVALID" and "1.0.0" in error.fix


def test_semantic_version_allows_mixed_prerelease_labels_and_zero_padded_build_labels():
    version = "0.2.3-01beta.0+build.001"
    pack = pack_format.parse(edited(files_of(), "pack.yaml", "version: 1.0.0", f"version: {version}"))

    assert pack.version == version


@pytest.mark.parametrize("pack_id", ["Reading List", '" reading-list "'])
def test_a_pack_id_must_be_a_slug(pack_id):
    error = refused(edited(files_of(), "pack.yaml", "id: reading-list", f"id: {pack_id}"))

    assert error.code == "PACK_MANIFEST_INVALID" and "hyphens" in error.fix


# --- parts -----------------------------------------------------------------------------------------------------------


def test_a_part_id_must_be_a_slug_as_written():
    error = refused(edited(files_of(), "pack.yaml", "id: books, kind: collection", 'id: "books\\n", kind: collection'))

    assert error.code == "PACK_PART_INVALID" and error.details["key"] == "id"


def test_a_part_kind_outside_the_three_is_refused():
    error = refused(edited(files_of(), "pack.yaml", "kind: skill", "kind: script"))

    assert error.code == "PACK_PART_INVALID" and "collection, skill, vocabulary" in error.fix


def test_a_part_whose_file_is_absent_names_the_file():
    files = files_of()
    del files["collections/books.md"]

    error = refused(files)

    assert error.code == "PACK_PART_INVALID" and "collections/books.md" in error.reason


def test_a_file_that_no_part_names_is_refused_but_the_readme_is_allowed():
    error = refused({**files_of(), "notes/extra.md": b"loose"})

    assert error.code == "PACK_SOURCE_INVALID" and "notes/extra.md" in error.reason
    assert pack_format.parse(files_of()).files["README.md"]


def test_a_skill_file_outside_a_skill_part_is_refused():
    error = refused({**files_of(), "extra/SKILL.md": b"---\nname: x\ndescription: y\n---\n"})

    assert error.code == "PACK_SOURCE_INVALID" and "outside a skill part" in error.reason


@pytest.mark.parametrize("filename", ["data.zip", "README.md"])
def test_a_nested_archive_is_refused(filename):
    error = refused({**files_of(), filename: zipped({"a": b"b"})})

    assert error.code == "PACK_SOURCE_INVALID" and "nested archives" in error.fix


@pytest.mark.parametrize("compression", ["", ":bz2", ":xz"])
def test_a_tar_cannot_be_a_readme(compression):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode=f"w{compression}") as archive:
        archive.addfile(tarfile.TarInfo("payload"))

    error = refused({**files_of(), "README.md": buffer.getvalue()})

    assert error.code == "PACK_SOURCE_INVALID" and "nested archives" in error.fix


@pytest.mark.parametrize("path", ["../Escape", "/abs/Place", "Sources/Books", "Evidence/Books", "_Packs/Books", "a//b", "_Schema/Books", "_schema/Books", "Records/_trash/Books"])
def test_a_path_must_stay_inside_the_managed_root_and_outside_protected_places(path):
    error = refused(edited(files_of(), "pack.yaml", "path: Records/Reading/Books", f"path: {path}"))

    assert error.code == "PACK_PART_INVALID" and "managed root" in error.fix


def test_a_part_folder_cannot_take_a_name_that_a_new_folder_may_not_hold():
    """An install that created a folder named with a full-width colon, which every other writer refuses as a new name."""
    error = refused(edited(files_of(), "pack.yaml", "path: Records/Reading/Books", "path: Records/Plan：books"))

    assert error.code == "PACK_PART_INVALID" and "new folder name may not hold" in error.reason


def test_two_parts_cannot_share_an_id():
    error = refused(edited(files_of(), "pack.yaml", "id: sessions, kind", "id: books, kind"))

    assert error.code == "PACK_PART_INVALID" and "own id" in error.fix


def test_a_collection_part_cannot_declare_storage_because_the_vault_decides_it():
    error = refused(edited(files_of(), "collections/books.md", "item_schema:", "storage: {strategy: sqlite}\nitem_schema:"))

    assert error.code == "PACK_PART_INVALID" and "storage" in error.reason


def test_distinct_parts_cannot_land_on_the_same_portable_skill_path():
    files = edited(files_of(), "pack.yaml", "  - {id: relations,",
                   "  - {id: other, kind: skill, file: skills/other/SKILL.md, path: Skills/READING-LIST}\n  - {id: relations,")
    files["skills/other/SKILL.md"] = b"---\nname: other\ndescription: A different skill.\n---\n"

    error = refused(files)

    assert error.code == "PACK_PART_INVALID"
    assert "land on the same page" in error.reason


def test_a_collection_part_cannot_carry_a_system_key():
    error = refused(edited(files_of(), "collections/books.md", "type: collection", "type: collection\nexomem_id: 1"))

    assert error.code == "PACK_PART_INVALID" and "exomem_id" in error.reason


def test_a_part_that_holds_a_row_is_refused_as_no_manifest():
    error = refused(edited(files_of(), "collections/books.md", "type: collection", "type: collection\nrecord_id: abc"))

    assert error.code == "PACK_PART_INVALID" and "without rows" in error.reason


def test_a_skill_part_needs_a_name_and_a_description():
    error = refused(edited(files_of(), "skills/reading/SKILL.md", "name: reading\n", ""))

    assert error.code == "PACK_PART_INVALID" and "no turn offers it" in error.fix


def test_a_whitespace_description_cannot_make_a_catalogue_skill():
    files = edited(files_of(), "skills/reading/SKILL.md",
                   "Use when the user reports finishing a reading session or shares a view on a book they read.", "'   '")
    assert refused(files).code == "PACK_PART_INVALID"


# --- vocabulary ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("verb", ["remove", "deprecate", "alias"])
def test_a_vocabulary_part_only_adds_keys(verb):
    error = refused({**files_of(), "vocabulary/relations.yaml": f"{verb}: {{vault.reading_note: x}}\n".encode()})

    assert error.code == "PACK_VOCABULARY_INVALID" and "a pack vocabulary part only adds keys" in error.reason


# --- symbols ---------------------------------------------------------------------------------------------------------


def test_a_literal_collection_identity_is_refused_where_a_symbol_belongs():
    literal = "11111111-1111-4111-8111-111111111111"
    error = refused(edited(files_of(), "collections/sessions.md", "collection: '@books'", f"collection: '{literal}'"))

    assert error.code == "PACK_SYMBOL_INVALID" and "not by a symbol" in error.reason


def test_a_symbol_that_names_no_part_is_refused():
    error = refused(edited(files_of(), "collections/sessions.md", "'@books'", "'@shelf'"))

    assert error.code == "PACK_SYMBOL_INVALID" and "@shelf" in error.reason


def test_a_reference_to_a_skill_part_is_refused_by_kind():
    error = refused(edited(files_of(), "collections/sessions.md", "collection: '@books'", "collection: '@reading'"))

    assert error.code == "PACK_SYMBOL_INVALID" and "skill part" in error.reason


def test_a_literal_capture_method_is_refused():
    error = refused(edited(files_of(), "collections/sessions.md", "method: '@reading'", "method: '[[Skills/reading-list/SKILL]]'"))

    assert error.code == "PACK_SYMBOL_INVALID" and "capture.method" in error.reason


def test_a_literal_link_to_another_part_path_is_refused_with_the_symbol_to_write():
    error = refused(edited(files_of(), "skills/reading/SKILL.md", "[[@books]]", "[[Records/Reading/Books/_collection]]"))

    assert error.code == "PACK_SYMBOL_INVALID" and "[[@books]]" in error.fix


def test_a_link_outside_the_pack_stays_as_written():
    pack = pack_format.parse(edited(files_of(), "skills/reading/SKILL.md", "[[@books]]", "[[Notes/Elsewhere]]"))

    assert "books" not in pack.part("reading").links


# --- capabilities ----------------------------------------------------------------------------------------------------


def test_a_capability_used_by_a_part_that_is_no_skill_is_refused():
    error = refused(edited(files_of(), "pack.yaml", "used_by: [reading]", "used_by: [books]"))

    assert error.code == "PACK_CAPABILITY_INVALID" and "skill parts" in error.fix


# --- bounds and zips -------------------------------------------------------------------------------------------------


def test_a_part_over_256_kib_is_refused():
    big = {**files_of(), "collections/books.md": b"x" * 300_000}

    with pytest.raises(PackError) as error:
        pack_format.read_zip(zipped(big))

    assert error.value.code == "PACK_TOO_LARGE" and "256 KiB" in error.value.reason


def test_a_zip_with_a_traversing_member_is_refused_by_the_shared_archive_check():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../pack.yaml", b"x")

    with pytest.raises(PackError) as error:
        pack_format.read_zip(buffer.getvalue())

    assert error.value.code == "PACK_SOURCE_INVALID" and "Rebuild the zip" in error.value.fix


def test_a_folder_with_a_symbolic_link_is_refused(tmp_path):
    copy = tmp_path / "pack"
    for name, content in files_of().items():
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        (copy / name).write_bytes(content)
    (copy / "link.md").symlink_to(copy / "README.md")

    with pytest.raises(PackError) as error:
        pack_format.read_folder(copy)

    assert error.value.code == "PACK_SOURCE_INVALID" and "symbolic link" in error.value.reason


# --- hostile text ------------------------------------------------------------------------------------------------------


def test_an_anchor_and_alias_in_a_part_file_is_refused_before_anything_expands_it():
    files = edited(files_of(), "collections/books.md", "lifecycle: active", "lifecycle: active\nroot: &x [a, b]\nalso: *x")

    error = refused(files)

    assert error.code == "PACK_PART_INVALID" and ("YAML anchor" in error.reason or "YAML alias" in error.reason) and error.details["part"] == "books"


def test_an_anchor_in_pack_yaml_is_refused():
    error = refused(edited(files_of(), "pack.yaml", "title: Reading list", "title: Reading list\nroot: &t [a, b]\nalso: *t"))

    assert error.code == "PACK_MANIFEST_INVALID" and ("YAML anchor" in error.reason or "YAML alias" in error.reason)


def test_a_value_written_twice_into_pack_text_comes_back_without_an_alias():
    shared = {"type": "string"}

    written = yaml_text.dump({"a": shared, "b": shared})

    assert "&" not in written and "*" not in written


def test_the_lineage_a_governed_move_writes_is_a_system_key_a_part_may_not_carry():
    files = edited(files_of(), "collections/books.md", "lifecycle: active", "lifecycle: active\nmoved_from: [{path: Old/Place}]")

    error = refused(files)

    assert error.code == "PACK_PART_INVALID" and error.details["key"] == "moved_from"


def test_text_that_only_the_vault_loader_accepts_is_refused_as_pack_yaml():
    # The vault loader accepts a tab after a key. The strict parser that gates pack text does not, so it never reaches a loader.
    bomb = "name:\treading-list\ndescription: x\nroot: &a [x, x]\nmore: [*a, *a]\nlift: *a"
    files = edited(files_of(), "collections/books.md", "lifecycle: active", f"lifecycle: active\n{bomb}")

    error = refused(files)

    assert error.code == "PACK_PART_INVALID" and "not YAML that a pack may use" in error.reason


def test_a_pack_title_must_be_one_short_line():
    error = refused(edited(files_of(), "pack.yaml", "title: Reading list", f"title: {'x' * 81}"))

    assert error.code == "PACK_MANIFEST_INVALID" and error.details["key"] == "title"


def _merge_bomb(levels: int = 10) -> str:  # ten levels stay under the nesting bound, so the merge key itself is what is refused
    text = "{k: 1}"
    for level in range(levels):
        text = f"{{<<: [&a{level} {text}, *a{level}]}}"
    return text


def test_a_merge_key_bomb_is_refused_before_a_loader_builds_it():
    # A merge key doubles a mapping inside the loader, so a check of the loaded value would come too late.
    files = {**files_of(), "pack.yaml": files_of()["pack.yaml"] + f"\nroot: {_merge_bomb()}\n".encode()}

    error = refused(files)

    assert error.code == "PACK_MANIFEST_INVALID" and "merge key" in error.reason


def test_a_bomb_inside_a_quoted_string_of_a_part_is_refused_because_the_page_writer_parses_each_string():
    files = edited(files_of(), "collections/books.md", "lifecycle: active", f'lifecycle: active\nnote: "z: {_merge_bomb()}"')

    error = refused(files)

    assert error.code == "PACK_PART_INVALID" and error.details["part"] == "books"


def test_an_explicit_tag_in_a_part_is_refused():
    error = refused(edited(files_of(), "collections/books.md", "lifecycle: active", "lifecycle: active\nreviewers: !!set {Ada}"))

    assert error.code == "PACK_PART_INVALID"


@pytest.mark.parametrize(("old", "new"), [
    pytest.param("lifecycle: active", 'lifecycle: active\n"x: &a [1]\nzz": 1', id="a-key-that-carries-yaml"),
    pytest.param("lifecycle: active", "lifecycle: active\n1: one", id="a-key-that-is-not-text"),
    pytest.param("lifecycle: active", 'lifecycle: active\nnote: "a\ufeffb"', id="a-byte-order-mark-in-a-string"),
])
def test_what_the_writers_cannot_write_back_as_read_is_refused_at_preview(old, new):
    error = refused(edited(files_of(), "collections/books.md", old, new))

    assert error.code == "PACK_PART_INVALID" and error.details["part"] == "books"


def test_a_byte_order_mark_that_hides_an_anchor_from_one_parser_is_refused():
    hidden = """lifecycle: active
notes: [a:
\ufeff &x yyy,
b:
\ufeff *x]"""

    error = refused(edited(files_of(), "collections/books.md", "lifecycle: active", hidden))

    assert error.code == "PACK_PART_INVALID" and error.details["part"] == "books"


def test_a_string_that_only_the_page_writers_parser_expands_is_refused():
    # The pure parser fails at `[q?, w]` and never reaches the anchors that libyaml, which the writer uses, goes on to read.
    bomb = "z: [q?, w]\n" + "\n".join(f"l{i}: &l{i} {{<<: [*l{max(i - 1, 0)}, *l{max(i - 1, 0)}]}}" for i in range(24))
    files = edited(files_of(), "collections/books.md", "lifecycle: active", "lifecycle: active\nnote: |-\n" + "".join(f"  {line}\n" for line in bomb.splitlines()))

    assert refused(files).code == "PACK_PART_INVALID"


@pytest.mark.parametrize("key", ["123", "true", "on", "null", "1.5", "2026-01-01"])
def test_a_key_that_the_writer_would_read_back_as_a_number_a_flag_or_a_date_is_refused(key):
    error = refused(edited(files_of(), "collections/books.md", "lifecycle: active", f'lifecycle: active\n"{key}": one'))

    assert error.code == "PACK_PART_INVALID" and error.details["part"] == "books"


@pytest.mark.parametrize("hidden", ["\U000e0041\U000e0042", "\u202e"])
def test_text_the_owner_cannot_see_in_the_preview_is_refused(hidden):
    files = edited(files_of(), "skills/reading/SKILL.md", "description:", "description:")
    files["skills/reading/SKILL.md"] = files["skills/reading/SKILL.md"] + f"\nRead it.{hidden}\n".encode()

    assert refused(files).code == "PACK_PART_INVALID"


def test_a_line_of_many_link_openings_is_refused_before_the_link_scan_reads_it():
    files = edited(files_of(), "skills/reading/SKILL.md", "description:", "description:")
    files["skills/reading/SKILL.md"] = files["skills/reading/SKILL.md"] + ("\n" + "[[ " * 5000).encode()

    assert refused(files).code == "PACK_PART_INVALID"


@pytest.mark.parametrize("separator", ["\n", "\r", "\x85", "\u2028"])
def test_a_line_of_link_openings_is_bounded_however_the_line_is_cut(separator):
    # The scanner's pattern stops at a newline only, so a different line break must not hide the openings from the bound.
    files = edited(files_of(), "skills/reading/SKILL.md", "description:", "description:")
    files["skills/reading/SKILL.md"] += ("\n" + separator.join(["[" * 80] * 150)).encode()

    assert refused(files).code == "PACK_PART_INVALID"


def test_a_long_run_of_backticks_is_refused():
    files = edited(files_of(), "skills/reading/SKILL.md", "description:", "description:")
    files["skills/reading/SKILL.md"] += ("\nx" + "`" * 20000 + "\n[[a]]\n").encode()

    assert refused(files).code == "PACK_PART_INVALID"


def test_yaml_nested_deeper_than_a_real_pack_is_refused_before_a_parser_recurses_over_it():
    deep = "[" * 30000 + "]" * 30000
    files = edited(files_of(), "collections/books.md", "lifecycle: active", f"lifecycle: active\nnotes: {deep}")
    quoted = edited(files_of(), "collections/books.md", "lifecycle: active", f"lifecycle: active\nnotes: '{deep}'")

    assert refused(files).code == "PACK_PART_INVALID" and refused(quoted).code == "PACK_PART_INVALID"


def test_a_value_that_is_not_a_finite_number_is_refused():
    error = refused(edited(files_of(), "collections/books.md", "lifecycle: active", "lifecycle: active\nscore: .nan"))

    assert error.code == "PACK_PART_INVALID"


def test_a_block_sequence_of_sequences_is_refused_by_its_depth_not_its_brackets():
    files = edited(files_of(), "collections/books.md", "lifecycle: active", "lifecycle: active\nnotes:\n" + "- " * 5000 + "x")

    assert refused(files).code == "PACK_PART_INVALID"


@pytest.mark.parametrize("escaped", ['"' + r"\x5b\x5bx\x7d\x7d" * 2000 + '"', '"' + r"\x60" * 5000 + '"'])
def test_an_escape_cannot_hide_a_link_run_or_a_backtick_run_from_the_bound(escaped):
    # The writers render the decoded string, so the bound reads the decoded string.
    files = edited(files_of(), "collections/books.md", "lifecycle: active", f"lifecycle: active\nnote: {escaped}")

    assert refused(files).code == "PACK_PART_INVALID"


@pytest.mark.parametrize("quote", ["", '"'])
def test_a_very_long_number_is_refused_plain_or_quoted(quote):
    # `1:1:1` reads as a base-60 integer, built by repeated big-integer arithmetic; a long digit run fails at Python's digit limit.
    files = edited(files_of(), "collections/books.md", "lifecycle: active", f"lifecycle: active\nnote: {quote}{':'.join(['1'] * 20000)}{quote}")

    assert refused(files).code == "PACK_PART_INVALID"


def test_many_links_in_one_part_are_refused():
    files = edited(files_of(), "skills/reading/SKILL.md", "description:", "description:")
    files["skills/reading/SKILL.md"] += ("\n" + "\n".join("[[@books]] " * 8 for _ in range(40))).encode()

    assert refused(files).code == "PACK_PART_INVALID"


def test_a_key_that_hides_a_run_of_links_behind_escapes_is_refused():
    files = edited(files_of(), "collections/books.md", "lifecycle: active", 'lifecycle: active\nextra:\n  ? "' + "\\x5b\\x5ba" * 2000 + '"\n  : 1')

    assert refused(files).code == "PACK_PART_INVALID"


def test_a_vocabulary_part_with_more_keys_than_a_registry_holds_is_refused():
    keys = "".join(f"  vault.k{number}: {{}}\n" for number in range(600))
    files = {**files_of(), "vocabulary/relations.yaml": f"upsert:\n{keys}".encode()}

    assert refused(files).code in {"PACK_VOCABULARY_INVALID", "PACK_MANIFEST_INVALID"}


def test_a_collection_part_with_more_fields_than_any_collection_holds_is_refused():
    fields = "\n".join(f"      f{number}: {{type: string}}" for number in range(200))
    files = edited(files_of(), "collections/books.md", "item_schema:", f"item_schema:\n  fields:\n{fields}\n  ignored:")

    assert refused(files).code == "PACK_PART_INVALID"


def test_a_pack_field_spec_that_holds_a_date_is_stored_as_text():
    import datetime

    from evermatter.domain_packs import mapped

    plain = mapped._plain({"finished": {"type": "date", "example": datetime.date(2024, 1, 1)}})

    assert plain == {"finished": {"type": "date", "example": "2024-01-01"}}


def test_two_vocabulary_parts_for_one_registry_that_together_exceed_what_a_registry_holds_are_refused():
    first = "".join(f"  vault.a{number}: {{}}\n" for number in range(300))
    second = "".join(f"  vault.b{number}: {{}}\n" for number in range(300))
    declared = "  - {id: relations, kind: vocabulary, registry: relations, file: vocabulary/relations.yaml}"
    files = edited(files_of(), "pack.yaml", declared, declared + "\n  - {id: second, kind: vocabulary, registry: relations, file: vocabulary/second.yaml}")
    files = {**files, "vocabulary/second.yaml": f"upsert:\n{second}".encode(), "vocabulary/relations.yaml": f"upsert:\n{first}".encode()}

    assert refused(files).code == "PACK_VOCABULARY_INVALID"


def test_a_frontmatter_with_thousands_of_values_is_refused_whatever_its_byte_size():
    # The page writer re-reads a page's YAML dozens of times per status write, so the count of values, not the bytes, bounds its cost.
    files = edited(files_of(), "skills/reading/SKILL.md", "description:", "x: [" + ",".join(["a"] * 5000) + "]\ndescription:")

    assert refused(files).code == "PACK_PART_INVALID"


def test_a_skill_with_a_long_frontmatter_is_refused():
    # The page writer re-reads a skill's frontmatter bytes dozens of times per status write.
    files = edited(files_of(), "skills/reading/SKILL.md", "description:", "notes: " + "word " * 4000 + "\ndescription:")

    assert refused(files).code == "PACK_PART_INVALID"


def test_a_tab_inside_a_frontmatter_value_is_refused():
    files = edited(files_of(), "skills/reading/SKILL.md", "description:", "note: \"a\\tb\"\ndescription:")

    assert refused(files).code == "PACK_PART_INVALID"


def test_a_pack_with_more_skills_than_the_limit_is_refused(monkeypatch):
    # Each skill is one governed page write at install, enable and disable.
    monkeypatch.setattr(pack_format, "MAX_SKILL_PARTS", 0)

    assert refused(files_of()).code == "PACK_TOO_LARGE"


def test_a_pack_with_more_links_than_the_limit_is_refused(monkeypatch):
    # Each link resolves through the vault's alias lookup at preview and again at install.
    monkeypatch.setattr(yaml_text, "MAX_LINK_OPENINGS_PER_PACK", 0)

    assert refused(files_of()).code == "PACK_TOO_LARGE"

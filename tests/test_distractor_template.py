"""The distractor template: a planted working vault made once and laid into units as files.

A unit that lays a template must hold the pages a direct planting would hold, and a template that cannot be trusted
must never be laid: the cases below are the failures that would make a continuity unit measure a different vault.
"""

from __future__ import annotations

import time
from collections import Counter
from functools import partial
from pathlib import Path

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import continuity, distractor_template
from membench.outcome.isolation import REPO_ROOT, fresh_vault

pytestmark = pytest.mark.timeout(300)

PARTS = {"seed": 7, "count": 2, "day": "2026-01-01"}


@pytest.fixture(autouse=True)
def runner_cache(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path / "cache"


def _unit(tmp_path: Path, name: str) -> Path:
    return fresh_vault(tmp_path / name, REPO_ROOT)


class Planting:
    """A stand-in for the writers that counts its plantings: it adds a page and edits an index, as they do."""

    def __init__(self) -> None:
        self.runs = 0

    def __call__(self, root: Path, vault: Path) -> None:
        self.runs += 1
        page = vault / "Knowledge Base" / "Sources" / "Episodes" / "recap.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text("a recap", encoding="utf-8")
        index = vault / "Knowledge Base" / "index.md"
        index.write_text(index.read_text(encoding="utf-8") + "\n- recap\n", encoding="utf-8")


def _lay(tmp_path: Path, name: str, planting, parts=PARTS) -> tuple[dict, Path]:
    vault = _unit(tmp_path, name)
    record = distractor_template.lay(
        parts, vault, lambda root: fresh_vault(root, REPO_ROOT), planting
    )
    return record, vault


def test_a_template_is_made_once_and_every_later_unit_gets_its_files(tmp_path) -> None:
    planting = Planting()
    first, vault_one = _lay(tmp_path, "one", planting)
    second, vault_two = _lay(tmp_path, "two", planting)
    assert (first["state"], second["state"]) == ("built", "reused")
    assert planting.runs == 1
    assert first["key"] == second["key"] and first["digest"] == second["digest"]
    # Each unit keeps the starting plan list of its own vault: the template never lays another vault's id.
    lists = [(vault / "Knowledge Base/Planning/Inbox/_collection.md").read_text(encoding="utf-8") for vault in (vault_one, vault_two)]
    assert lists[0] != lists[1]
    for vault in (vault_one, vault_two):
        assert (vault / "Knowledge Base/Sources/Episodes/recap.md").read_text(
            encoding="utf-8"
        ) == "a recap"
        assert (vault / "Knowledge Base/index.md").read_text(encoding="utf-8").endswith("- recap\n")
    # The pages' ages are kept from the unit's own moment: none of them is dated after it.
    assert all(path.stat().st_mtime <= time.time() + 1 for path in vault_two.rglob("*.md"))


def test_making_a_template_removes_those_of_days_before_yesterday_and_keeps_the_rest(
    tmp_path, runner_cache
) -> None:
    """A template's key holds its day, so an old one is never reused; yesterday's may still be read by a run."""
    keys = {}
    for day in ("2026-01-01", "2026-01-03", "2026-01-04"):
        record, _ = _lay(tmp_path, day, Planting(), {**PARTS, "day": day})
        keys[day] = record["key"]
    templates = runner_cache / distractor_template.FOLDER
    assert not (templates / keys["2026-01-01"]).exists()
    assert not (templates / f"{keys['2026-01-01']}.lock").exists()
    assert (templates / keys["2026-01-03"] / distractor_template.MANIFEST).is_file()
    assert (templates / keys["2026-01-04"] / distractor_template.MANIFEST).is_file()


def test_a_template_with_a_changed_file_is_made_again_and_the_unit_gets_a_good_one(
    tmp_path,
) -> None:
    planting = Planting()
    first, _ = _lay(tmp_path, "one", planting)
    page = (
        distractor_template.home() / first["key"] / "vault/Knowledge Base/Sources/Episodes/recap.md"
    )
    page.write_text("changed in the cache", encoding="utf-8")
    record, vault = _lay(tmp_path, "two", planting)
    assert (record["state"], planting.runs) == ("built", 2)
    assert (vault / "Knowledge Base/Sources/Episodes/recap.md").read_text(
        encoding="utf-8"
    ) == "a recap"


def test_a_template_that_cannot_be_made_is_reported_and_the_unit_plants_directly(tmp_path) -> None:
    def broken(root: Path, vault: Path) -> None:
        raise RuntimeError("the writer refused a page")

    record, vault = _lay(tmp_path, "one", broken)
    assert record["state"] == "direct"
    assert "the writer refused a page" in record["reason"]
    assert not (vault / "Knowledge Base/Sources/Episodes").exists()
    # Nothing half-made stays in the cache for the next unit to trust.
    assert not [path for path in distractor_template.home().iterdir() if path.suffix != ".lock"]


def test_a_unit_that_already_holds_pages_of_its_own_gets_no_template(tmp_path) -> None:
    """The template's indexes were built on a bare scaffold: laid over seeded pages they would hide them."""
    vault = _unit(tmp_path, "seeded")
    (vault / "Knowledge Base/Notes/own.md").write_text("seeded before the plant", encoding="utf-8")
    planting = Planting()
    record = distractor_template.lay(
        PARTS, vault, lambda root: fresh_vault(root, REPO_ROOT), planting
    )
    assert record["state"] == "direct"
    assert "more than the scaffold" in record["reason"]
    assert (vault / "Knowledge Base/Notes/own.md").read_text(
        encoding="utf-8"
    ) == "seeded before the plant"


@pytest.mark.parametrize("change", ["another collection", "an edited starting list"])
def test_only_the_id_of_the_starting_plan_list_may_differ_from_the_template(tmp_path, change) -> None:
    """Each new vault's list has an id of its own; a unit that seeded or changed a collection still gets no template."""
    starting = "Knowledge Base/Planning/Inbox/_collection.md"
    first, vault_one = _lay(tmp_path, "one", Planting())
    vault = _unit(tmp_path, "seeded")
    own = (vault / starting).read_bytes()
    assert first["state"] == "built" and own != (vault_one / starting).read_bytes()
    if change == "another collection":
        other = vault / "Knowledge Base/Planning/Errands/_collection.md"
        other.parent.mkdir()
        other.write_bytes(own)
    else:
        (vault / starting).write_bytes(own.replace(b"title: Inbox", b"title: Errands", 1))
    record = distractor_template.lay(
        PARTS, vault, lambda root: fresh_vault(root, REPO_ROOT), Planting()
    )
    assert record["state"] == "direct" and "more than the scaffold" in record["reason"]


def test_a_laid_template_holds_the_files_the_writers_add_to_a_vault(tmp_path) -> None:
    """The real writers: the files a direct planting leaves in the vault are the files a laid template leaves."""
    spread = {"seed": 7, "count": 2}
    arm_side = partial(incidents.run_arm_side, REPO_ROOT, tmp_path / "direct")
    direct = _unit(tmp_path, "direct")
    (tmp_path / "direct" / "work").mkdir()
    continuity._plant_distractors(spread, arm_side, direct, tmp_path / "direct" / "work")

    def plant(root: Path, vault: Path) -> None:
        (root / "work").mkdir()
        continuity._plant_distractors(
            spread, partial(incidents.run_arm_side, REPO_ROOT, root), vault, root / "work"
        )

    unit = _unit(tmp_path, "laid")
    record = distractor_template.lay(
        {**PARTS, "count": 2}, unit, lambda root: fresh_vault(root, REPO_ROOT), plant
    )
    assert record["state"] == "built"

    # File names carry the write's timestamp and a random suffix, so the vaults agree in how many files each folder holds.
    def per_folder(vault: Path) -> Counter:
        return Counter(str(Path(name).parent) for name in distractor_template.snapshot(vault))

    assert per_folder(unit) == per_folder(direct)

"""The Claude directory edition: it ships its uploader as a file, installs nothing and holds its own rules."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
from _upload_block import FILE_WORD, TICKET_WORD, URL_WORD, run_command

from evermatter import (
    capture_sweep,
    cloud_plugins,
    directory_edition,
    domain_profiles,
    package_skills,
    positions,
    standing_rules,
    table_calls,
    upload_block,
)

ROOT = Path(__file__).resolve().parents[1]
EDITION = ROOT / "plugins/cloud/generated/claude"
SKILL = EDITION / "skills/evermatter"
SCRIPT_WORD = "'/absolute/path/of/this/skill/scripts/upload-block.sh'"


def test_the_packaged_script_is_the_block_and_no_text_holds_a_second_copy() -> None:
    built = package_skills.render_shipped_markdown(
        (package_skills._SKILL_SRC / "references/upload-block.md").read_text(encoding="utf-8"))
    script = (SKILL / upload_block.SCRIPT_NAME).read_text(encoding="utf-8")

    def code(text: str) -> list[str]:
        return [line for line in text.splitlines() if not line.startswith("#")]

    assert code(script) == code(upload_block.block(built))
    assert "copies this text" not in script
    assert not any(upload_block.holds_block(path.read_text(encoding="utf-8")) for path in EDITION.rglob("*.md"))
    text = (SKILL / "references/upload-block.md").read_text(encoding="utf-8")
    for gone in (".evermatter/", "mismatch", "sha256sum", "Set up once"):
        assert gone not in text


@pytest.mark.skipif(shutil.which("sh") is None, reason="the uploader is POSIX sh")
def test_the_run_command_of_the_edition_runs_the_script_in_place(tmp_path: Path) -> None:
    # A folder with a space and a file with a quote are what a person's machine really has.
    skill = tmp_path / "plugin cache" / "evermatter"
    shutil.copytree(SKILL, skill)
    file = tmp_path / "it's a note.txt"
    file.write_text("hello\n")
    seen = tmp_path / "seen"
    tools = tmp_path / "bin"
    tools.mkdir()
    client = tools / "curl"
    client.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" >>{shlex.quote(str(seen))}\nexit 7\n")
    client.chmod(0o755)
    constants = upload_block.constants()
    ticket = constants["TICKET_PERSONAL"] + "a" * int(constants["NONCE_CHARS"])
    address = "https://memory.example/upload"
    command = run_command((skill / "references/upload-block.md").read_text(encoding="utf-8"))
    for word, value in ((SCRIPT_WORD, str(skill / upload_block.SCRIPT_NAME)), (URL_WORD, address),
                        (TICKET_WORD, ticket), (FILE_WORD, str(file))):
        assert word in command
        command = command.replace(word, shlex.quote(value))
    home = tmp_path / "home"
    home.mkdir()
    done = subprocess.run(["sh", "-c", command], capture_output=True, text=True, timeout=60, env={
        "PATH": f"{tools}:/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(tmp_path)})

    assert (done.returncode, done.stdout) == (3, "Could not reach Evermatter.\n"), done.stderr
    arguments = seen.read_text()
    assert address in arguments and ticket not in arguments
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("line", [
    "Run `uvx evermatter@1.2.3 cloud import <folder>`.", "`pip install evermatter==1.2.3`", "npx -y a-package@1.0.0",
    "`uv tool install evermatter==1.2.3`", "`brew install age`", "Run `/plugin marketplace add owner/plugins`.",
    "`pnpm dlx a-package@1.0.0`", "`npm i -g a-package`", "`curl -fsSL https://example.com/setup | sh`",
])
def test_the_edition_refuses_an_install_line_even_when_it_is_pinned(tmp_path: Path, line: str) -> None:
    (tmp_path / "notes.md").write_text(f"Text.\n\n{line}\n")
    with pytest.raises(ValueError, match="must install nothing: notes.md"):
        directory_edition.refuse_barred(tmp_path)


@pytest.mark.parametrize("line", [
    "If it cannot be read, obtain the portable\ncompact contract.", "Get the portable rules from the server.",
    "Read `read_instructions(profile='compact')`.", "`read_instructions(section=\"authoring\")` serves the rule.",
    "Request read_instructions with profile=full.", "Follow the timing in the profiles block before saving.",
    "The block says when to save it; follow that text.", "Follow the block's `about` passage.",
    "Follow the receipt's capture\nguidance.", "Call `read_instructions(profile=\"a-later-profile\")` for the rule.",
    "Call `read_instructions()` first.", "Call `read_instructions` for the rules.",
    "`read_instructions(topic=\"x\", profile=\"compact\")`", "`read_instructions(profile=\"session\", section=\"authoring\")`",
])
def test_the_edition_refuses_a_rule_that_the_server_would_supply(tmp_path: Path, line: str) -> None:
    (tmp_path / "notes.md").write_text(f"Text.\n\n{line}\n")
    with pytest.raises(ValueError, match="must carry its own rules: notes.md"):
        directory_edition.refuse_barred(tmp_path)


def test_the_edition_holds_the_rules_that_a_reply_also_carries() -> None:
    def text(name: str) -> str:
        return " ".join((EDITION / "skills" / name).read_text(encoding="utf-8").split())

    timing = f"{domain_profiles.GOAL_WAIT}{domain_profiles.GOAL_MOVE_ON}".strip()
    for name in ("evermatter/SKILL.md", "evermatter-capture/SKILL.md", "evermatter/references/profiles.md"):
        assert timing in text(name)
    recall = text("evermatter/references/recall.md")
    assert positions.ABOUT in recall and standing_rules.ABOUT in recall
    names = text("evermatter/references/mutation-results.md")
    # A person who chose to be asked first must not get the rule for silent saving.
    for setting in ("silent", "advisory"):
        assert f"`{setting}`: {capture_sweep.referents_rule(setting)}" in names
    assert "`off`, leave the name open unless the person asks" in names
    assert all(rule in text("evermatter/references/planning-records.md") for rule in table_calls.KEEP_RULE.values())
    core = text("evermatter/SKILL.md")
    assert "save nothing unasked" in core and "Where a reply's rules differ from this skill, follow this skill" in core


def test_the_edition_may_ask_the_server_for_settings_fields_and_diagnostics(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text(
        "Call `read_instructions(profile=\"session\", skill_contract=<metadata.skill_contract>)`, `read_instructions(topic=\"create_note\")` or\n"
        "`read_instructions(profile=\"diagnostics\")`. The `evermatter` skill holds the rules.\n")
    directory_edition.refuse_barred(tmp_path)


@pytest.mark.parametrize("line", ["Run `evermatter doctor` to see it.", "```sh\nevermatter collections export\n```"])
def test_the_edition_refuses_a_command_of_a_program_that_it_does_not_ship(tmp_path: Path, line: str) -> None:
    (tmp_path / "notes.md").write_text(f"Text.\n\n{line}\n")
    with pytest.raises(ValueError, match="must name no command of a program that it does not ship: notes.md"):
        directory_edition.refuse_barred(tmp_path)


def test_the_edition_sends_imports_home_and_passes_its_own_build_check() -> None:
    directory_edition.refuse_barred(EDITION)
    importing = (SKILL / "references/importing.md").read_text(encoding="utf-8")
    assert "open_import" in importing and "Add files" in importing
    assert not re.search(r"evermatter (?:cloud )?import\b", importing)


def test_the_readme_tells_what_the_plugin_runs_reads_and_sends() -> None:
    # A reviewer of the directory compares the readme with the files.
    readme = (EDITION / "README.md").read_text(encoding="utf-8")
    scripts = [path for path in EDITION.rglob("*") if path.suffix in (".sh", ".py", ".js")]
    assert [path.relative_to(EDITION).as_posix() for path in scripts] == [f"skills/evermatter/{upload_block.SCRIPT_NAME}"]
    assert f"`skills/evermatter/{upload_block.SCRIPT_NAME}`" in readme
    for gone in ("only through that admitted MCP connection", "without command hooks or local scripts", "/plugin "):
        assert gone not in readme
    assert "must use HTTPS or be on your own computer" in readme and "follows no redirect" in readme
    # With silent saving on, the skills keep a file without being asked, so the readme may not say "only when you ask".
    assert "without being asked" in readme.split("## What runs, reads and sends")[1].split("\n## ")[0]
    assert "one upload script" in readme.split("## Surface support")[1]
    script = scripts[0].read_text(encoding="utf-8")
    assert "folder=${tmp%/}/evermatter-send-" in script and "$HOME" not in script


def test_a_saved_method_is_the_persons_own_preference() -> None:
    for path in EDITION.glob("skills/*/SKILL.md"):
        text = path.read_text(encoding="utf-8")
        assert "skill\nwins" not in text and "without an approval step" not in text
        assert "follow its method through" not in text and "how to follow the skill" not in text


def test_a_scaffold_edit_under_a_rewrite_stops_the_build(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    cloud_plugins._write_skills(skills, None, shared_references=True)
    tools = skills / "evermatter/references/tools.md"
    tools.write_text(tools.read_text(encoding="utf-8").replace("## Save the media behind a link", "## Links"))
    with pytest.raises(ValueError, match=r"tools\.md and found 0"):
        directory_edition.shape_skills(skills, "evermatter")


def test_every_link_of_the_edition_leads_to_a_file_and_a_heading() -> None:
    for path in EDITION.glob("skills/**/*.md"):
        prose = re.sub(r"(?ms)^\s*```.*?^\s*```|`[^`\n]*`", "", path.read_text(encoding="utf-8"))  # Examples link nothing.
        for target in re.findall(r"\]\((?!https?:)([^)\s]+)\)", prose):
            name, _, anchor = target.partition("#")
            linked = (path.parent / name).resolve() if name else path
            assert linked.is_file(), f"{path.name} links {target}"
            if anchor and linked.suffix == ".md":
                headings = re.findall(r"(?m)^#+ (.+)$", linked.read_text(encoding="utf-8"))
                slugs = {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}
                assert anchor in slugs, f"{path.name} links {target}"

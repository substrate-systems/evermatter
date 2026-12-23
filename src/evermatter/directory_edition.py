"""The Claude directory edition's own shape of the core skill.

Claude's plugin directory refuses a plugin that installs a package, or that has the agent assemble and run code. Its
published remedy is to ship the code in the plugin. So this edition holds the upload block as a script file that the
agent runs in place, names no package install, and leaves out what only a personal server or the local command line
can do, because the edition connects to Evermatter Cloud alone. The directory's policy also bars a plugin that pulls
its behavioural instructions from elsewhere. The rules ship in this edition's skills, so it drops the scaffold's
fallback that reads them from the server, and says what the server's reply holds: the person's saved settings. A
method that the person saved is their own note, used within their request. Every other edition keeps the scaffold's
text.

Each rewrite names the text that it replaces. A scaffold edit that moves this text stops the build, so the edition
never ships half rewritten.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import capture_sweep, domain_profiles, positions, standing_rules, table_calls, upload_block

#: A package launcher or installer. The directory holds a version for a reviewer even when the package is pinned.
# nosemgrep: ep-word-search, ep-lexical-intent -- closed set of package launchers for a submission lint, not a vocabulary.
_INSTALL = re.compile(
    r"\b(?:uvx|npx|bunx|pipx)\s+\S|\b(?:pip3?|uv|npm|pnpm|yarn|brew|cargo|gem)\s+(?:tool\s+)?(?:install|add|run)\b"
    r"|\bnpm\s+i\b|\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|da|z)?sh\b"
    r"|\b(?:pnpm|yarn)\s+dlx\b|\bgit\s+clone\b|/plugin\s+(?:marketplace|install)\b"
)
#: A rule that the text has the agent take from the server. The first pattern is a closed list: the name stands only in a
#: call for a tool's fields, for the session's settings or for diagnostics. The rest are known phrases.
# nosemgrep: ep-regex-over-markup -- `<metadata.skill_contract>` is the skill text's literal placeholder, not markup.
_SERVER_RULES = re.compile(
    r"read_instructions(?!\((?:topic=[^,()`]+|profile=\"session\", skill_contract=<metadata\.skill_contract>"
    r"|profile=\"diagnostics\")\))|\bportable\s+(?:\w+\s+)?contract\b|\bportable\s+rules\b"
    r"|\btiming\s+in\s+the\s+profiles\s+block\b|\bfollow\s+that\s+text\b|\b(?:block|receipt)'s\s+(?:`about`|capture\s+guidance)"
)
#: A command of the Evermatter program, which this edition does not ship.
_OWN_PROGRAM = re.compile(r"(?m)(?:`|^\s*)(?:evermatter|exomem)\s+[a-z][\w-]*")
_BARRED = (
    ("must install nothing", _INSTALL),
    ("must carry its own rules", _SERVER_RULES),
    ("must name no command of a program that it does not ship", _OWN_PROGRAM),
)

_SET_UP = """## The script

The uploader is a file of this plugin: `scripts/upload-block.sh` in the same skill folder as this `references` folder.
Run it where it is. Never copy it, change it or write your own. When you cannot find it, tell the person that you
could not set up the uploader, and send nothing.

"""
_RUN = """```sh
T='TICKET' sh '/absolute/path/of/this/skill/scripts/upload-block.sh' 'URL' '/absolute/path/of/the/file'
```
"""
_IMPORTS = """## Imports and downloads

A download needs no command. The reply carries a `link`. Give that link to the person, who opens it signed in.

An import into Evermatter Cloud needs no command either: the person adds the files on their Home page
([importing](importing.md)).
"""
_CLOUD_IMPORT = """## Cloud prerequisites

Call `observe_transfer(action="import_handoff")` first. Give the person the link in `open_import`. It opens their
signed-in Home page, where they choose "Add files" and pick the files, a ZIP or an export. A folder goes as a ZIP.
Run no command for an import, install nothing, and never upload a folder's files yourself.

"""
#: The shared step fetches a file with a launcher, which this edition may not name, so it keeps the link alone.
_RECOVER = """## Recover a stored original

1. Call `download_files(pages=["<title of the stored file or its page>"])`, up to eight pages.
2. A file has no link when the reply gives none, or gives a `link` that is not a web address, such as a
   blocked-credential notice. Never pass such a value on. Name the page, say that this file has no link, and say what
   the person can do: on Evermatter Cloud, "Export everything" under "Your data" on their Home page holds every
   stored original, when Home offers it; on a personal server, the reply's `path` names the file in their memory
   folder.
3. Otherwise give the person the reply's link. It opens while they are signed in: if it asks for sign-in, they sign
   in, and only if the download does not start do they open the link again. This plugin has no download step, also
   when a reply names one.

To look at an image, use `media.image` instead; it needs no download.
"""
#: Rules on when to save and how to judge that a reply also carries, copied from the code that serves them.
_GOAL_TIMING = f"For a goal you offer as a profile line: {domain_profiles.GOAL_WAIT}{domain_profiles.GOAL_MOVE_ON}".rstrip()
_KEEP_TABLES = "\n".join(f"- {rule}" for rule in table_calls.KEEP_RULE.values())
_OPEN_NAMES = (
    f"When `proactive_capture` is `silent`: {capture_sweep.referents_rule('silent')}\n"
    f"When it is `advisory`: {capture_sweep.referents_rule('advisory')}\n"
    "When it is `off`, leave the name open unless the person asks. A subject that the person lowered takes the lower value."
)
_CANDIDATES = (
    r"Check `read_instructions` on candidate connectors\.",
    "Read the `store` block of `read_instructions(profile=\"session\", skill_contract=<metadata.skill_contract>)` on "
    "candidate connectors.",
)
_CLOUD_FLOW = """1. Give the person the Home link from `open_import`. They add the files there. When the page says that
   the files do not fit, tell the person, and keep the source folder.
"""


#: The readme's account of what the edition does on the person's machine, which the directory checks against the files.
WHAT_RUNS = """## What runs, reads and sends

- **Runs:** one script, `skills/evermatter/scripts/upload-block.sh`, when the assistant keeps a file and the client
  allows the command. It keeps a file because you ask, or, while silent saving is on in your Evermatter settings,
  without being asked: a file that you share, such as a receipt, or one that it makes for you. The script needs `sh`
  and `curl`. The plugin has no hooks, installs nothing and downloads no code.
- **Reads:** the file that it keeps. The script reads no password, key or token from your machine.
- **Sends:** that file, to the upload address that your signed-in connection gave for it, with a ticket that works for
  that upload only. The address must use HTTPS or be on your own computer, and the script follows no redirect.
  Everything else goes through the MCP connection.
- **Writes:** a private folder in your system's temporary folder, so that a cut upload can resume. The script removes
  its record there when the upload settles.

"""


def _section(heading: str) -> str:
    """A pattern for one level-two section, up to the next one or the end."""
    return rf"(?ms)^## {re.escape(heading)}\n.*?(?=^## |\Z)"


#: For each file of the core skill: the pattern of a passage and the text that takes its place, each found exactly once.
_REWRITES: dict[str, tuple[tuple[str, str], ...]] = {
    "SKILL.md": (
        (r"(?s)Inspect the exposed `read_instructions` schema: if it lacks\n`skill_contract`, .*?marks compact fallback, not "
         r"loaded session rules\. The static skill\ncannot tell you a user's current overrides\. Generic MCP clients without "
         r"this skill\n"
         r"obtain their portable operating contract from compact `read_instructions`\.\n",
         "The rules stand in this skill.\nThat reply adds the person's saved settings, what this connection offers and "
         "notices for the person.\nA server reply can also word rules, for example when this skill is from another "
         "release. Where a reply's rules\ndiffer from this skill, follow this skill, within the person's settings. If "
         "the server rejects the call, save\nnothing unasked.\n"),
        _CANDIDATES,
        (r"in the `read_instructions` reply's", "in the session reply's"),
        (r"If the applicable local procedure\ncannot be read, obtain the portable compact contract; do not improvise a write\.",
         "If the applicable procedure\ncannot be read, do not improvise a write."),
        (r"For a goal you offer as a profile line, follow the timing in the profiles block before saving automatically\.",
         _GOAL_TIMING),
        (r"A skill's result carries a `skill` block: how to follow the skill, and the skills its steps link\.",
         "A skill's result carries a `skill` block, which names the skills that its steps link."),
        (r"If a required reference cannot be read, obtain the portable contract through\n`read_instructions`; do not "
         r"improvise a mutation whose rules remain unavailable\.",
         "If a required reference cannot be read, do not improvise a mutation whose rules remain unavailable."),
        (r"When an owner skill covers the task, read it and\nfollow its method through the matching workflow's calls\. On what "
         r"to capture and where it goes, the owner\nskill wins\. On how to write, these rules win, and the server enforces "
         r"them either way\.",
         "It is a note that the user saved about how they\nwant such a task done. When one covers the task, read it and use it "
         "as the user's own preferences for\nwhat to capture and where it goes, within what they ask for now. The rules of "
         "this skill still govern\nhow to write."),
        (r"A skill is followed without an approval step, so write, change, move or delete one only when",
         "Write, change, move or delete an owner skill only when"),
    ),
    "references/upload-block.md": (
        (r"(?m)^Evermatter returns values, never commands\. This text is the only place that holds the command\.$",
         "Evermatter returns values, never commands. The command stands under \"Run it\"."),
        (_section("Set up once"), _SET_UP),
        (r"(?ms)^```sh\n\( f=.*?^```\n", _RUN),
        (r"(?m)^\| 5 \| The run command found .*\n", ""),
        (_section("Imports and downloads"), _IMPORTS + "\n"),
        (_section("The block"), ""),
    ),
    "references/tools.md": (
        (r"which \[upload-block\]\(upload-block\.md\) holds with its run command\.",
         "whose run command [upload-block](upload-block.md) holds."),
        (r" Copy the block once to a private file,\n   then run the run command with", "\n   Run it with"),
        (r"(?m)^   With the CLI, `evermatter attach <file> --handoff-file .*\n   the reply saved as JSON;.*\n", ""),
        (r" A local client with a local token can run\n`evermatter attach <file> --lane source` \(CLI only\) and pass "
         r"the printed handle in `files`\.", ""),
        (r"Save it with the person's own browser\n   \(the next section\), or save the text",
         "Ask the person for the text or the file,\n   or save the text"),
        (_section("Save the media behind a link"), ""),
        (_section("Recover a stored original"), _RECOVER + "\n"),
    ),
    "references/importing.md": (
        (_section("Cloud prerequisites"), _CLOUD_IMPORT),
        (r"(?ms)^1\. Send the files to the server\..*?(?=^2\. Wait until the import)", _CLOUD_FLOW),
    ),
    # Rules that other editions read from the server. The write itself is checked there in every edition.
    "references/semantic-authoring.md": (
        (r"obtain `read_instructions\(profile='compact', section='authoring'\)` and read "
         r"`semantic_authoring\.minimum_semantic_unit` for current structural applicability and the status-class rule\. Apply",
         "apply"),
        (r"; request read_instructions with profile=full for history guidance\.", "."),
    ),
    "references/vocabulary.md": (
        (r"A `read_instructions` summary is", "The session reply's summary is"),
        (r"`read_instructions\(section='vocabulary'\)` gives the policy block, and `read_instructions\(topic='schema\.save'\)`\n",
         "`read_instructions(topic='schema.save')`\n"),
        (r"Current structural applicability comes from\n`semantic_authoring\.minimum_semantic_unit` in "
         r"`read_instructions\(section='authoring'\)`\.",
         "\"Exact applicability\" in\n[the authoring contract](semantic-authoring.md) says which pages need a semantic unit."),
    ),
    "references/profiles.md": (
        (r"the served profiles block says\nhow to offer the line and when to save it; follow that text, which is kept in one place\.\n"
         r"Follow an explicit request to save without asking again\. Never save a declined line\.",
         f"{domain_profiles.GOAL_OFFER}{domain_profiles.GOAL_WAIT}{domain_profiles.GOAL_MOVE_ON}".rstrip()
         + "\nFollow an explicit request to save without asking again."),
        (r" On the owner's own machine, `evermatter project bind <project>`\n  inside the repository does the same\.", ""),
    ),
    "references/recall.md": (
        (r"on a `read_instructions` reply means", "on the session reply means"),
        (r"follow the block's `about` passage\. An empty", f"judge as follows. {positions.ABOUT} An empty"),
        (r"Follow the block's `about` passage\. Apply a rule that settles the turn and\n  name its title and date; do not ask "
         r"the question again\. When `supersession` is `unchecked`, a later\n  change may not be shown\. A `partial` or "
         r"`unavailable` block means rules may exist that are not shown\.", standing_rules.ABOUT),
    ),
    "references/mutation-results.md": (
        (r" Resolve it first\.\nFor a stable name that is central to the text or recurring, follow the receipt's capture guidance\.\nOtherwise leave "
         r"it open, so", f"\n\n{_OPEN_NAMES}\n\nAn open name stays, so"),
    ),
    "references/planning-records.md": (
        (r"the section's `text` leads with which\ntables to keep under the vault's capture setting: follow it\.",
         "the capture setting in force\nsays which tables to keep. Apply only its own line:\n\n"
         f"{_KEEP_TABLES}\n\n{table_calls.CAPTURE_SCOPES_YIELD}"),
        (r"`read_instructions` on each names\n", "`read_instructions(topic=<operation>)` names\n"),
    ),
    # Commands of the local program, for an owner who runs a server.
    "references/vault-care.md": (
        (r" The CLI-only command is\n`evermatter collections export [^`]*`, run with the service stopped\.", ""),
        (r"\nThe CLI-only command is `evermatter collections cutover [^`]*`, run with the\nservice stopped\. ", "\n"),
        (r"with a new `--backup-to` file", "with a new backup file"),
    ),
    "references/engagement.md": (
        (r"`read_instructions\(\)` reports the effective level under `engagement` for every client\. Use that\n",
         "The session call in the core skill's \"Loading the tools\" reports the effective level under `engagement`. Use that\n"),
        (r"on the first user turn after\n`read_instructions`, after", "on the first user turn after\nthe session call, after"),
        (r" When `engagement` carries `hook_cadence`,\n`evermatter prominence <level>` .*", ""),
    ),
    "references/write-scope.md": (
        (r" `evermatter personalize` \(CLI only\) .*", ""),
    ),
    "references/audit-checks.md": (
        (r"; `evermatter store-mode status` names them on the host\.", "."),
    ),
    "project-keys.yaml": (
        (r"the environment wins, and\n# `evermatter doctor` shows the style in force and where it came from\.",
         "the environment\n# wins."),
    ),
}
#: The same for each workflow skill's opening lines.
_WORKFLOW_REWRITES = (
    _CANDIDATES,
    (r"load it; a client that cannot load it calls\n`read_instructions\(profile=\"compact\"\)` for the portable rules\.",
     "load it."),
    (r"the same file sits in the `evermatter` skill's folder, and `read_instructions\(section=\"authoring\"\)` serves it too\.",
     "the same file sits in the `evermatter` skill's folder."),
    (r"read it with `read_page` and follow its method through the steps below: it decides (what to [a-z ]+ and where it goes)\.",
     r"read it with `read_page` and use it as the user's own saved preferences for \1, within what they ask for now."),
)
#: And for single workflow skills: a step that rests on a local command, and a rule that a reply carries.
_SINGLE_REWRITES = {
    "evermatter-media": (
        (r"If `read_instructions` says this client's tool list", "If a server reply says this client's tool list"),
    ),
    "evermatter-capture": (
        (r"For a goal you offer as a profile line, follow the timing in the profiles block before saving automatically\.",
         _GOAL_TIMING),
    ),
    "evermatter-ingest": (
        (r"For the media behind a link, such as a video post, follow \[Save the media behind a link\][^:]*: the person runs "
         r"`evermatter save` on their own machine, .*? its comments\.",
         "For the media behind a link, such as a video post, save the link and the person's note, and file the media only "
         "when the person gives you the file."),
    ),
}


def _rewrite(path: Path, name: str, rewrites: tuple[tuple[str, str], ...]) -> None:
    text = path.read_text(encoding="utf-8")
    for pattern, replacement in rewrites:
        text, count = re.subn(pattern, lambda match, new=replacement: match.expand(new), text)
        if count != 1:
            raise ValueError(
                f"The directory edition rewrites one passage of {name} and found {count}: {pattern[:80]!r}. "
                "Bring directory_edition.py in line with the scaffold"
            )
    path.write_text(text.rstrip("\n") + "\n", encoding="utf-8", newline="\n")


def shape_skills(skills: Path, core: str) -> None:
    """Rewrite the built skills for the directory: the upload block becomes a script file of the core skill."""
    skill = skills / core
    reference = skill / "references" / upload_block.REFERENCE_NAME
    script = skill / upload_block.SCRIPT_NAME
    script.parent.mkdir()
    script.write_text(upload_block.script(reference.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    for name, rewrites in _REWRITES.items():
        _rewrite(skill / name, name, rewrites)
    for path in sorted(skills.glob("*/SKILL.md")):
        if path.parent.name != core:
            extra = _SINGLE_REWRITES.get(path.parent.name, ())
            _rewrite(path, f"{path.parent.name}/SKILL.md", _WORKFLOW_REWRITES + extra)


def refuse_barred(package: Path) -> None:
    """Refuse a directory package that installs something, takes a rule from the server or names a command it lacks.

    The rewrites above only know the passages that they name. This reads the whole package, so a new passage of the
    scaffold cannot bring one of the three back.
    """
    for path in sorted(package.rglob("*")):
        if path.suffix.lower() not in (".md", ".txt", ".json", ".yaml", ".yml", ".sh") or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for rule, pattern in _BARRED:
            found = pattern.search(text)
            if found:
                raise ValueError(
                    f"Claude directory edition {rule}: {path.relative_to(package).as_posix()} holds {found.group(0)!r}"
                )

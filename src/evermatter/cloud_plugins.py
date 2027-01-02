"""Build and check the public Evermatter provider packages."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import tomllib
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import jsonschema

from . import (
    bounded_yaml,
    client_config,
    directory_edition,
    openai_edition,
    package_skills,
    upload_block,
    workflow_skills,
)
from .capabilities import FULL_LIST, OPENAI_LIST
from .vault_skills import DESCRIPTION_MAX_CHARS

_SCHEMA_BASE = "https://agent-plugins.org/schemas/1.0.0/"

# Each generated edition maps to its provider, whether it carries command hooks and
# whether it bundles the Cloud MCP server. The Claude directory admits command hooks
# only from Verified organizations, so its edition omits them; the hooked edition ships
# through the repository marketplace. The connector edition carries the same hooks and
# skills without a server, for an account that already connects Evermatter itself
# (a self-hosted server or a separately added connector); a bundled server would add a
# second, unauthenticated connection to the wrong account there. The server edition is a
# template: hooks, skills and a server at the placeholder origin its definition names (a
# reserved `.invalid` host), which each self-hosted server replaces with its own before
# serving it (`self_hosted_plugin`). The Codex edition carries the same hooks for Codex. It ships
# through this repository's Codex marketplace, because OpenAI's directory takes no hooks. The
# Antigravity edition ships as a release archive and the Grok Build edition installs from this
# repository at a release tag; each carries the hooks its client can use (`_write_antigravity_hooks`, `_write_grok_hooks`).
_EDITIONS = {
    "claude": ("claude", False, True),
    "claude-hooks": ("claude", True, True),
    "claude-connector-hooks": ("claude", True, False),
    "claude-server": ("claude", True, True),
    "openai": ("openai", False, True),
    "codex-hooks": ("codex", True, True),
    "antigravity": ("antigravity", True, True),
    "antigravity-server": ("antigravity", True, True),
    "grok": ("grok", True, True),
}
#: The editions that ChatGPT and Codex install. Evermatter Cloud gives a login from them a tool list of its own.
_OPENAI_LIST_PROVIDERS = ("openai", "codex")
# Codex reads a marketplace from `.agents/plugins/marketplace.json` in a repository. The root file lists the
# `codex-hooks` edition from its generated folder, so a marketplace pinned to a tag serves that tag's hooks.
CODEX_MARKETPLACE = Path(".agents/plugins/marketplace.json")
_GENERATED = "plugins/cloud/generated"
# One account-level setting decides how often the hooks ask; each hooked edition's readme says so in these words.
_HOOK_LEVEL = (
    "The hooks learn the involvement level of your Evermatter account when the assistant reads "
    "your instructions or changes the level, and keep it for a day. "
)
_HOOK_LEVEL_UNKNOWN = (
    "If you never chose a level, they use the one that the server reports. Until the first such reply, and "
    "from a day after the last one, they hold no level and do not guess: each prompt gets a text that sends "
    "the assistant to your saved level, and no save is asked for. In a conversation longer than a day, that "
    "can last until the assistant reads your instructions again. "
)
_HOOK_LEVEL_CHANGED = (
    "Earlier versions of this plugin did guess: with no level they acted at the one in this machine's "
    "Evermatter settings, or at `balanced`, so they could ask for a save after a commit or a push. "
    "The hooks keep the level in the plugin's data folder. They refuse it when that folder, or one above it "
    "(except a sticky one, such as `/tmp`), gives write access to everyone, to a group that is not your private "
    "one, or through an access list, when another account owns it, or when a symbolic link is on its path. They "
    "then never learn the level and ask for no save, unless the environment variable `EVERMATTER_PROMINENCE` sets "
    "a level, and no message says so. To correct it, take that write access away or make the folder yours, or "
    "give Claude Code a configuration folder whose path holds no link. "
)
# A self-hosted server's own plugin keeps the resolution of a local install (`_write_hooks`).
_HOOK_LEVEL_LOCAL = "Until then they use the level in this machine's Evermatter settings, or `balanced`. "
_HOOK_LEVEL_ANTIGRAVITY = (
    "While the plugin is connected to the Evermatter service of this machine, they also ask that service for the level "
    "at each message you send. With any other server they ask nothing, and nothing of this machine's service reaches "
    "the conversation. "
)
_HOOK_CADENCE = (
    "At `balanced` the capture check runs after a turn that lands work (a commit, push, merge, "
    "pull request or a file handed over). At `maximal` it runs after each substantial reply, "
    "within a short per-session cooldown, and a few typed turns are enough to ask for an "
    "episode record even when nothing landed."
)
# Grok Build gives the hooks no transcript that they can read, so nothing shows a landing.
_HOOK_CADENCE_NO_TRANSCRIPT = (
    "Below `maximal`, and while they hold no level, the hooks ask for nothing: they cannot see a commit, a "
    "push or a file handed over, so saving rests on {saving}. At `maximal` the capture hook counts the "
    "turns that you typed. After a few of them without an episode record it asks the assistant to save "
    "one. Each ask that you leave without a record doubles the turns needed before the next ask, and an "
    "episode record saved through an Evermatter tool resets the count. "
)
_CODEX_EDITION = "codex-hooks"
# Grok Build reads Claude-format plugins, so its manifest is the Claude one. It installs a subfolder of a repository
# at a tag by itself, so this repository lists it in no marketplace: that route would follow the default branch.
_GROK_EDITION = "grok"
# Antigravity needs `rootConversationId` in the hook payload, which CLI 1.5.22 and App 2.38 introduced.
_ANTIGRAVITY_SCHEMA = "https://antigravity.google/schemas/v1/plugin.json"
# Antigravity cuts the body of a preloaded skill after this many bytes and keeps the top, and `agy plugin validate`
# warns about a longer body: "Preloaded body limit" in https://antigravity.google/docs/skills.
_ANTIGRAVITY_SKILL_BODY_MAX_BYTES = 24_000
# The core skill passes that limit. Its Antigravity copy therefore moves whole sections into files under
# `references/`, in this order and only until the body fits, and says in their place when to read each file. The
# sections that one kind of task needs come first. When the build says that the body is too long again, choose the
# next section here: the levels in "Proactive engagement" and the sections that every turn needs stay in the body.
_ANTIGRAVITY_MOVED_SECTIONS = {
    "Owner skills": (
        "when an entry in the `skills` of a `recall_context` reply covers the task, and before you follow, save or "
        "change an owner skill"
    ),
    "What Evermatter does on its own": (
        "before you save, link or restructure without being asked, and before you supersede, merge or delete anything"
    ),
    "Memory connectors": (
        "when several Evermatter connections exist, the user names another one, or a save is refused as read-only"
    ),
    "Durable references": "before you cite a page, show its ref or add IDs to older pages",
    "Global stance": "when a `recall_context` reply holds `stance`, and before you save or change a standing line",
    "Workflow skills": "before you choose one of the sibling workflow skills",
    "When Evermatter is unreachable": "when an Evermatter tool is missing or its server does not answer",
    # The last resort: its table names the procedure to read before each kind of save.
    "Loading the tools": "before you use any Evermatter tool other than `recall_context`, `search_memory` or `read_page`",
}
# An edition whose definition says `packaged` ships inside the Python package, because
# the wheel, the sdist and the container images take only `src/` as input. It is outside
# the marketplace, and it keeps the release placeholder in its skills and manifest so a
# release cut does not change it; the installed server fills in its own release.
_PACKAGED_SOURCE = Path("src/evermatter/_plugins")
# Gemini CLI installs an extension from the GitHub release asset whose name starts with its
# platform (`linux.`, `darwin.` or `win32.`, `findReleaseAsset` in the CLI), and falls back to the
# whole source tarball when none does. The release therefore carries one small archive of the
# `gemini` edition under each platform name (`release_asset_aliases` in the definition). The
# repository root keeps only the manifest, which Gemini CLI's gallery crawler reads; the root
# holds none of the folders that Gemini CLI loads from an extension root, so a tarball install
# adds no instructions, commands or hooks beyond the server.
GEMINI_MANIFEST = "gemini-extension.json"
PACKAGED_EDITION_DIR = Path(__file__).parent / "_plugins"
# claude.ai rejects an uploaded plugin whose description exceeds 500 characters
# ("Plugin description must be at most 500 characters", observed on 2026-11-25; the
# limit is not in the published docs). The name format is the documented directory
# rule: lowercase letters, digits and hyphens, up to 64, starting and ending with a
# letter or digit.
_CLAUDE_DESCRIPTION_MAX = 500
_CLAUDE_PLUGIN_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
# An installer prefix immediately naming the package unpinned (`uvx evermatter`,
# `pip install evermatter`) or a floating tag resolves a mutable source at run time;
# the reviewer's "untrusted or mutable" finding covers both. Only the pinned
# spellings `evermatter@<release>` and `evermatter==<release>` admit the suffix,
# and the old `exomem` spellings stay under the same rule during the
# compatibility window. A pinned extras form, `evermatter[link]==<release>`, is pinned like the plain one.
_MUTABLE_EVERMATTER_INSTALL = re.compile(
    r"(?:evermatter|exomem)@latest|(?:uvx?|pipx?|pip3?)\s+(?:(?:tool\s+)?install\s+)?[\"']?(?:evermatter|exomem)\b(?![\w=@-])(?!\[[\w,-]+\]==)"
)  # nosemgrep: ep-word-search, ep-lexical-intent -- closed set of pip/uv installer names for a submission lint, not a vocabulary.


def server_plugin_name(origin: str) -> str:
    """The plugin name for one self-hosted server, stable across uploads of its plugin."""
    host = urlsplit(origin).netloc.lower()
    # Plugin names admit lowercase letters, digits and hyphens: this folds a host's other
    # characters (dots, a port's colon) into hyphens. It checks shape, not meaning.
    slug = re.sub(r"[^a-z0-9]+", "-", host).strip("-")
    name = f"evermatter-{slug}"
    if len(name) <= 64:
        return name
    # A long host keeps a digest, so two hosts that share a prefix keep distinct names.
    return f"{name[:55].rstrip('-')}-{_sha256(host.encode())[:8]}"


def _definition(root: Path) -> dict:
    return json.loads((root / "plugins/cloud/definition.json").read_text(encoding="utf-8"))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def release_identity(root: Path) -> dict:
    root = Path(root)
    definition = _definition(root)
    corpus = root / "plugins/cloud/evals/cases.json"
    return {
        "version": tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "version"
        ],
        "skills_digest": workflow_skills.skills_digest(),
        "corpus_digest": _sha256(corpus.read_bytes()),
        "profile": definition["profile"],
        "resource": definition["resource"],
    }


def _released(root: Path) -> bool:
    """Whether the committed archives and ``release.json`` are the ones of the project's own version.

    A release writes them, and nothing else does: it bumps the version, so they no longer match and the build
    replaces them. A change between two releases leaves them as they are. When every change to a skill wrote them,
    each release conflicted with every open pull request that touched one.
    """
    try:
        release = json.loads((root / "plugins/cloud/generated/release.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    return release["version"] == release_identity(root)["version"]


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def zip_entry(name: str) -> zipfile.ZipInfo:
    """An archive entry with a fixed date and mode, so that equal content gives equal archives."""
    info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    return info


def _zip_tree(source: Path, target: Path) -> None:
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(source.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(source).as_posix()
            archive.writestr(
                zip_entry(relative), path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9
            )


def _refuse_former_name(package: Path) -> None:
    """Refuse a public listing that shows the former product name or the company host to a reviewer.

    Every edition copies the skill scaffold, so a mention there stops the whole build: write
    "legacy identity key" or "legacy scheme" in the scaffold instead.
    """
    for path in sorted(package.rglob("*")):
        if not path.is_file():
            continue
        name = path.relative_to(package).as_posix()
        text = path.read_bytes().decode("utf-8", "ignore")
        if path.suffix == ".md":
            # The upload block's wire tokens keep their original spelling (see upload_block.prose).
            text = upload_block.prose(text)
        text = (name + "\n" + text).lower()
        for former in ("exomem", "substratesystems.io"):
            if former in text:
                raise ValueError(f"Public directory edition must not name {former}: {name}")


def _refuse_mutable_install(package: Path, edition: str) -> None:
    """Refuse a shipped document that installs or runs the package from a mutable source."""
    for document in sorted(package.rglob("*.md")):
        if _MUTABLE_EVERMATTER_INSTALL.search(document.read_text(encoding="utf-8", errors="replace")):
            raise ValueError(
                f"{edition} must not install code from a mutable source: "
                + document.relative_to(package).as_posix()
            )


def _validate_openai(root: Path, package: Path) -> None:
    # Public submission is narrower than the local/workspace plugin runtime.
    # https://developers.openai.com/plugins/deploy/submission
    manifests = [json.loads((package / "plugin.json").read_text(encoding="utf-8"))]
    for directory in (".codex-plugin", ".claude-plugin"):
        compatibility = package / directory / "plugin.json"
        if compatibility.exists():
            manifests.append(json.loads(compatibility.read_text(encoding="utf-8")))

    def declares(value: object, field: str) -> bool:
        if isinstance(value, dict):
            return field in value or any(declares(item, field) for item in value.values())
        if isinstance(value, list):
            return any(declares(item, field) for item in value)
        return False

    if any(declares(manifest, "hooks") for manifest in manifests) or any(
        package.rglob("hooks.json")
    ):
        raise ValueError("OpenAI public submission does not support lifecycle hooks")
    if any(declares(manifest, "apps") for manifest in manifests) or any(package.rglob(".app.json")):
        raise ValueError("OpenAI public submission does not support app references")
    _refuse_mutable_install(package, "OpenAI public submission")
    _refuse_former_name(package)
    for stem, filename in (("plugin", "plugin.json"), ("mcp", "mcp.json")):
        schema = json.loads(
            (root / "plugins/cloud/schemas" / f"{stem}.schema.json").read_text(encoding="utf-8")
        )
        value = json.loads((package / filename).read_text(encoding="utf-8"))
        if stem == "mcp":
            for server in value["mcpServers"].values():
                auth = server.get("extensions", {}).get("com.openai", {}).get("auth", {})
                # OpenAI's documented auth types; its portal refuses OAuth without both endpoints.
                if auth.get("type") not in {"none", "oauth", "mixed", "api_key"}:
                    raise ValueError("OpenAI MCP auth.type must be none, oauth, mixed or api_key")
                if auth["type"] in {"oauth", "mixed"} and not (
                    auth.get("authorizationUrl") and auth.get("tokenUrl")
                ):
                    raise ValueError("OpenAI MCP OAuth needs authorizationUrl and tokenUrl")
            # OpenAI requires each server's extensions["com.openai"].auth, which the
            # Agent Plugins 1.0.0 schema does not list yet; validate everything else.
            value = {
                **value,
                "mcpServers": {
                    key: {k: v for k, v in server.items() if k != "extensions"}
                    for key, server in value["mcpServers"].items()
                },
            }
        jsonschema.validate(value, schema)


def _validate_claude_manifest(manifest: dict) -> None:
    """Refuse a Claude manifest that claude.ai's plugin upload or directory would reject."""
    if not _CLAUDE_PLUGIN_NAME.fullmatch(manifest["name"]):
        raise ValueError(f"Claude plugin name is not lowercase-hyphenated: {manifest['name']!r}")
    if len(manifest["description"]) > _CLAUDE_DESCRIPTION_MAX:
        raise ValueError(
            f"Claude plugin {manifest['name']} description has {len(manifest['description'])} "
            f"characters; claude.ai admits at most {_CLAUDE_DESCRIPTION_MAX}"
        )


def _validate_skill_descriptions(skills: Path) -> None:
    """Refuse a skill whose parsed description claude.ai's upload would reject.

    The Agent Skills format caps a description at `DESCRIPTION_MAX_CHARS`, and claude.ai refuses an
    upload past it; the core skill's description carries the recall triggers.
    """
    for path in sorted(skills.glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        _, front, _ = workflow_skills._frontmatter_parts(text, path)  # noqa: SLF001 - the one front-matter splitter
        description = bounded_yaml.safe_load(front)["description"]
        if len(description) > DESCRIPTION_MAX_CHARS:
            raise ValueError(
                f"Skill {path.parent.name} description has {len(description)} "
                f"characters; claude.ai admits at most {DESCRIPTION_MAX_CHARS}"
            )


def _validate_claude_directory(package: Path, max_text_bytes: int | None = None) -> None:
    _refuse_former_name(package)
    directory_edition.refuse_barred(package, max_text_bytes)
    manifest = json.loads((package / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    if "hooks" in manifest:
        raise ValueError("Claude directory edition must not declare hooks")


def _copy_hook_scripts(root: Path, directory: Path, stems: tuple[str, ...]) -> None:
    """Copy the canonical hook scripts into an edition. The shell launchers stay out: the
    registrations use Python exec form, and the launchers' computed paths block directory validation."""
    directory.mkdir()
    for stem in stems:
        filename = f"evermatter_{stem.replace('-', '_')}.py"
        shutil.copyfile(root / "src/evermatter/_hooks" / filename, directory / filename)


def _leave_scripts_to_the_server(package: Path) -> None:
    """Empty the hook scripts of a packaged edition, whose server fills them in (`own_script`).

    With their text in the committed archive, any two branches that edit a hook script would conflict on it.
    """
    for path in package.glob("*/evermatter_*.py"):
        path.write_bytes(b"")


def own_script(entry: str) -> bytes | None:
    """This install's text of the hook script that `entry` of a packaged edition names; None for any other entry."""
    folder, _, name = entry.rpartition("/")
    if folder not in ("hooks", "scripts") or not (name.startswith("evermatter_") and name.endswith(".py")):
        return None
    return (Path(__file__).parent / "_hooks" / name).read_bytes()


#: The hooks that act on the involvement level take it from the account alone in an edition that connects to one:
#: this machine's settings describe a local vault, and with no level the hooks ask for nothing.
_ACCOUNT_LEVEL_FLAG = "--account-level"


def _write_hooks(
    root: Path, target: Path, provider: str, *, account_level: bool, level_tools: str | None = None
) -> None:
    """Register release-owned hooks without implementing provider behaviour.

    Claude takes the exec form and expands `CLAUDE_PLUGIN_ROOT` itself. Codex takes a shell command
    that reads `PLUGIN_ROOT`, with a Windows command beside it.
    """
    from . import install_hook

    hooks = target / "hooks"
    _copy_hook_scripts(
        root, hooks, ("retrieve-nudge", "capture-nudge", "continuation-checkpoint", "tool-result")
    )
    # The self-hosted credential module reads local credentials and builds the
    # authenticated REST requests. The hooks load it only when it is deployed,
    # so the Cloud archive omits it.
    codex = provider == "codex"
    events = (
        ("UserPromptSubmit", "retrieve-nudge", None),
        # Synchronous: its marks must land before the Stop hook reads them.
        ("PostToolUse", "tool-result", client_config.TOOL_RESULT_MATCHER),
        ("Stop", "capture-nudge", None),
        *(
            (event, "continuation-checkpoint", matcher)
            for event, matcher in install_hook._CONTINUATION_EVENTS[provider]
        ),
    )
    root_variable, data_variable = (
        ("PLUGIN_ROOT", "PLUGIN_DATA") if codex else ("CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA")
    )
    registrations = {}
    for event, stem, matcher in events:
        script = f"evermatter_{stem.replace('-', '_')}.py"
        arguments = ["--client", provider, "--hook-home-env", data_variable]
        if stem != "continuation-checkpoint":
            arguments.extend(("--activation-mode", "mcp"))
            if account_level:
                arguments.append(_ACCOUNT_LEVEL_FLAG)
        if stem == "tool-result" and level_tools:
            arguments.extend(("--level-tools", level_tools))
        if codex:
            tail = " ".join(arguments)
            handler = {
                "type": "command",
                "command": (
                    f'python3 {install_hook._CODEX_PYTHON_FLAGS} "${{{root_variable}}}/hooks/{script}" {tail}'
                ),
                # `py -3` finds the Windows launcher; the Windows shell expands the plugin variables itself. Forward
                # slashes are valid for Python on Windows; a JSON-escaped backslash path reads as a UNC share to the
                # public-artifact privacy gate.
                "commandWindows": (
                    f"py -3 {install_hook._CODEX_WINDOWS_PYTHON_FLAGS} "
                    f'"%{root_variable}%/hooks/{script}" {tail}'
                ),
                "timeout": 5,
            }
        else:
            handler = {
                "type": "command",
                "command": "python3",
                "args": [f"${{{root_variable}}}/hooks/{script}", *arguments],
                "timeout": 5,
            }
        group = {"hooks": [handler]}
        if matcher:
            group["matcher"] = matcher
        registrations[event] = [group]
    document = {"hooks": registrations}
    if not codex:
        document = {
            "description": "Canonical Evermatter MCP activation, governed capture and local continuation.",
            **document,
        }
    (hooks / "hooks.json").write_bytes(_json_bytes(document))


# Antigravity and Grok Build run the tool-result hook after each Evermatter tool call and the capture hook when a
# turn ends. Grok Build's prompt hook only records that a person typed the turn, because it cannot add text.
# Antigravity adds what changed before a model call, beside its always-on rule. The capture hook loads the checkpoint
# script as its state library and the retrieve script for its test of typed text, so both ship beside it.
_NATIVE_HOOK_STEMS = ("tool-result", "capture-nudge", "retrieve-nudge", "continuation-checkpoint")  # nosemgrep: ep-word-set -- the file names of the hook scripts that these editions ship.
_NATIVE_HOOK_ARGUMENTS = f"--activation-mode mcp {_ACCOUNT_LEVEL_FLAG}"


def _write_antigravity_hooks(root: Path, target: Path, definition: dict, *, self_hosted: bool) -> None:
    """The Antigravity `hooks.json` and the scripts it runs, under `scripts/`.

    Antigravity runs a plugin hook with the plugin folder as its working directory and
    documents relative paths there, not `${PLUGIN_ROOT}`. State lives under `~/.gemini`, which
    `--client antigravity` selects. The start file runs each script from compiled code, which counts for the
    message hook: the client runs it before every model call. It answers there, not at `SessionStart` too, because
    that event fires right before the first of these calls and not when a conversation is resumed.

    The level is what the plugin's own server told. Only a self-hosted plugin's message hook asks for the level and
    the start context, and only while the plugin is connected to the service of this machine.
    """
    from . import install_hook
    from ._hooks import evermatter_retrieve_nudge as retrieve

    stems = ("hook-start", "antigravity", *_NATIVE_HOOK_STEMS, *(("local-credentials",) if self_hosted else ()))
    _copy_hook_scripts(root, target / "scripts", stems)

    server_tools = f"mcp_{definition['server_key']}_"
    # The client names a plugin's tools after the plugin and its server (seen on CLI 1.6.2), and the tools of a
    # server that the person added after that server alone. Saves through both count; only the plugin's teach.
    own_tools = f"mcp_{definition['name']}_{definition['server_key']}_"

    def handler(stem: str) -> dict:
        module = f"evermatter_{stem.replace('-', '_')}"
        tail = f" --level-tools {own_tools}" if stem == "tool-result" else ""
        asks = self_hosted and stem == "antigravity"  # for the start context
        return {
            "type": "command",
            "command": (
                f"python3 ./scripts/evermatter_hook_start.py {module} --client antigravity {_NATIVE_HOOK_ARGUMENTS}{tail}"
                + (" --self-hosted" if asks else "")
            ),
            "timeout": install_hook._entry_timeout(retrieve.SESSION_START_BUDGET_SECONDS) if asks else 5,
        }

    document = {
        "evermatter-message": {"PreInvocation": [handler("antigravity")]},
        "evermatter-tool-result": {
            "PostToolUse": [
                # The second name calls a tool that the client did not load eagerly, of any server.
                {"matcher": f"{server_tools}.*|call_mcp_tool", "hooks": [handler("tool-result")]}
            ]
        },
        "evermatter-capture": {"Stop": [handler("capture-nudge")]},
    }
    (target / "hooks.json").write_bytes(_json_bytes(document))


def _write_grok_hooks(root: Path, target: Path, definition: dict) -> None:
    """The Grok Build `hooks/hooks.json` and the scripts it runs. Grok Build reads Claude's format,
    runs the command through a shell and exports `GROK_PLUGIN_ROOT` and `GROK_PLUGIN_DATA`."""
    from ._hooks import evermatter_tool_result as tool_result

    hooks = target / "hooks"
    _copy_hook_scripts(root, hooks, _NATIVE_HOOK_STEMS)
    own_tools = f"{definition['server_key']}__"

    def handler(stem: str) -> dict:
        script = f"evermatter_{stem.replace('-', '_')}.py"
        tail = f" --level-tools {own_tools}" if stem == "tool-result" else ""
        return {
            "type": "command",
            "command": (
                f'python3 "$GROK_PLUGIN_ROOT/hooks/{script}" --client grok '
                f"--hook-home-env GROK_PLUGIN_DATA {_NATIVE_HOOK_ARGUMENTS}{tail}"
            ),
            "timeout": 5,
        }

    document = {
        "hooks": {
            # Synchronous: its marks must land before the Stop hook reads them.
            "PostToolUse": [
                {"matcher": f"{own_tools}.*|{tool_result.GROK_HELPER_TOOL}", "hooks": [handler("tool-result")]}
            ],
            "Stop": [{"hooks": [handler("capture-nudge")]}],
            "UserPromptSubmit": [{"hooks": [handler("retrieve-nudge")]}],
        }
    }
    (hooks / "hooks.json").write_bytes(_json_bytes(document))


# The Antigravity Marketplace asks publishers not to override local customizations with remote instructions, and the
# rule sends the agent to the server's instructions.
_ANTIGRAVITY_OWN_RULES_FIRST = (
    "The user's own Antigravity rules, skills and settings come before this text and before any Evermatter reply."
)
# Added to the one-line description: the Marketplace card recommends 120 to 160 characters.
_ANTIGRAVITY_DESCRIPTION_TAIL = "Recalls past work and saves decisions at the level you choose."


def _antigravity_rule() -> str:
    """The always-on rule, from the activation text that the hook script keeps beside its per-level texts."""
    from ._hooks import evermatter_retrieve_nudge as retrieve

    return f"{retrieve.MCP_ACTIVATION_RULE} {_ANTIGRAVITY_OWN_RULES_FIRST}\n"


def _antigravity_mcp_config(definition: dict, resource: str) -> bytes:
    """The Cloud server with every tool eager, so that the assistant holds the tools that the rule names from the
    first call on. The hooks read a tool that the client loaded on demand as well."""
    from .cloud_plugin_tools import tool_names

    return _json_bytes(
        {
            "mcpServers": {
                definition["server_key"]: {
                    "serverUrl": resource,
                    "tools": {name: {"eager": True} for name in tool_names()},
                }
            }
        }
    )


def _antigravity_manifest(definition: dict, version: str, display_name: str) -> dict:
    """The `plugin.json` of the Antigravity edition. Its schema admits no other field."""
    return {
        "$schema": _ANTIGRAVITY_SCHEMA,
        "name": definition["name"],
        "displayName": display_name,
        "version": version,
        "description": f"{definition['one_liner']} {_ANTIGRAVITY_DESCRIPTION_TAIL}",
        "logo": "assets/icon.png",
        "suggestedPrompts": definition["default_prompts"][:3],
        "author": definition["author"],
        "homepage": definition["homepage"],
        "repository": definition["repository"],
        "license": definition["license"],
        "keywords": definition["keywords"],
    }


def _codex_manifest(definition: dict, identity: dict, display_name: str) -> dict:
    """The `.codex-plugin/plugin.json` of the hooked Codex edition.

    Codex loads `skills/`, `.mcp.json` and `hooks/hooks.json` from the plugin root.
    """
    interface = {
        "displayName": display_name,
        "shortDescription": definition["short_description"],
        "longDescription": definition["description"],
        "developerName": definition["author"]["name"],
        "category": "Productivity",
        "defaultPrompt": definition["default_prompts"],
        "capabilities": ["Read", "Write"],
        "websiteURL": definition["homepage"],
        "supportURL": definition["support"],
        "privacyPolicyURL": definition["privacy"],
        "termsOfServiceURL": definition["terms"],
        "composerIcon": "./assets/icon-small.png",
        "logo": "./assets/icon.png",
    }
    return {
        "name": definition["name"],
        "version": identity["version"],
        "description": definition["description"],
        "author": definition["author"],
        "homepage": definition["homepage"],
        "repository": definition["repository"],
        "license": definition["license"],
        "keywords": definition["keywords"],
        "skills": "./skills/",
        "mcpServers": "./.mcp.json",
        "interface": interface,
    }


def _codex_marketplace(definition: dict) -> bytes:
    """The repository's Codex marketplace. A `local` source keeps the plugin at the marketplace's own ref."""
    return _json_bytes(
        {
            "name": definition["codex_marketplace"]["name"],
            "interface": {"displayName": definition["display_name"]},
            "plugins": [
                {
                    "name": definition["name"],
                    "source": {"source": "local", "path": f"./{_GENERATED}/{_CODEX_EDITION}"},
                    "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                    "category": "Productivity",
                }
            ],
        }
    )


def skill_files(release: str | None, *, shared_references: bool = False) -> dict[str, str]:
    """Every file of every skill, by its path in a plugin's ``skills/`` folder.

    A skill that ``needs`` a tool stays out while Evermatter Cloud does not list that tool.
    """
    from .cloud_plugin_tools import tool_names

    served = {None, *tool_names()}
    return {
        f"{name}/{relative}": content
        for name in (
            workflow_skills.CORE_SKILL_NAME,
            *(str(item["name"]) for item in workflow_skills.list_skills() if item.get("needs") in served),
        )
        for relative, content in package_skills.skill_payload(
            name, release=release, shared_references=shared_references
        ).items()
    }


def _write_skills(skills: Path, release: str | None, *, shared_references: bool = False) -> None:
    for relative, content in skill_files(release, shared_references=shared_references).items():
        path = skills / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")


def _antigravity_body_bytes(text: str, source: Path) -> int:
    """The size of a skill's body as `agy plugin validate` reports it: without the blank lines around it."""
    body = workflow_skills._frontmatter_parts(text, source)[2]  # noqa: SLF001 - the one front-matter splitter
    return len(body.removeprefix("\n---\n").strip().encode("utf-8"))


def _fit_antigravity_core_skill(skill: Path) -> None:
    """Move sections of the core skill into its `references/` until the body fits Antigravity's limit."""
    text = skill.read_text(encoding="utf-8")
    for heading, when in _ANTIGRAVITY_MOVED_SECTIONS.items():
        if _antigravity_body_bytes(text, skill) <= _ANTIGRAVITY_SKILL_BODY_MAX_BYTES:
            break
        section = re.search(rf"(?ms)^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text)
        if section is None:
            raise ValueError(f"The core skill has no section {heading!r} to move for the Antigravity edition")
        name = heading.lower().replace(" ", "-") + ".md"
        # The moved text sits beside the files that it links to.
        moved = section[1].strip().replace("](references/", "](")
        with (skill.parent / "references" / name).open("x", encoding="utf-8", newline="\n") as file:
            file.write(f"# {heading}\n\n{moved}\n")
        pointer = f"## {heading}\n\nRead `references/{name}` {when}.\n\n"
        text = text[: section.start()] + pointer + text[section.end() :]
    skill.write_text(text.rstrip("\n") + "\n", encoding="utf-8", newline="\n")


def _validate_antigravity_skill_bodies(skills: Path) -> None:
    for path in sorted(skills.glob("*/SKILL.md")):
        size = _antigravity_body_bytes(path.read_text(encoding="utf-8"), path)
        if size > _ANTIGRAVITY_SKILL_BODY_MAX_BYTES:
            raise ValueError(
                f"Skill {path.parent.name} has a body of {size} bytes; Antigravity loads at most "
                f"{_ANTIGRAVITY_SKILL_BODY_MAX_BYTES}. Move a whole section into its references"
            )


def write_antigravity_skills(skills: Path, release: str | None, *, shared_references: bool = False) -> None:
    _write_skills(skills, release, shared_references=shared_references)
    _fit_antigravity_core_skill(skills / workflow_skills.CORE_SKILL_NAME / "SKILL.md")
    _validate_antigravity_skill_bodies(skills)


def _build_gemini_edition(definition: dict, version: str, target: Path) -> None:
    """Write the Gemini CLI extension archive's contents: the Cloud server and every skill."""
    target.mkdir()
    manifest = {
        "name": definition["name"],
        "version": version,
        "description": definition["claude_summary"],
        # `type: "http"` selects streamable HTTP; Gemini CLI's validator marks the older
        # `httpUrl` spelling deprecated. Gemini CLI discovers OAuth and registers itself
        # dynamically on the server's first 401, so the entry names no client or scope.
        "mcpServers": {definition["server_key"]: {"type": "http", "url": definition["resource"]}},
    }
    (target / GEMINI_MANIFEST).write_bytes(_json_bytes(manifest))
    # Gemini CLI loads every folder under `skills/` and lists its description, so each Cloud skill
    # ships as in the other editions.
    _write_skills(target / "skills", None)
    shutil.copyfile(package_skills.APACHE_LICENSE, target / "LICENSE")


def _disclosures(definition: dict, tool_list: str) -> str:
    """The readme sections that say what the tools do to a person's memory and how recordings are handled.

    A store reviewer reads these before it approves a listing. The tool lines come from the command
    surface's own descriptions and hints, so a tool added there is named without an edit here.
    """
    from .cloud_plugin_tools import disclosure_lines

    return (
        "## What the tools do\n\n"
        "Most Evermatter tools only read your memory. These tools change something in your account. "
        "Each line says what the tool does and where it can reach:\n\n"
        + "\n".join(disclosure_lines(definition["tool_lines"], definition["tool_notes"], tool_list))
        + "\n\n## Recordings and voices\n\n"
        + definition["recordings"]
        + "\n\n"
    )


def _numbered(steps: list[str], version: str) -> str:
    """A numbered list of imperative steps, with the release in each `{version}` slot."""
    return "".join(
        f"{number}. {step.replace('{version}', version)}\n" for number, step in enumerate(steps, 1)
    ) + "\n"


def build_packages(
    root: Path, output: Path | None = None, package_output: Path | None = None
) -> dict:
    root = Path(root)
    definition = _definition(root)
    identity = release_identity(root)
    workflow_skills.validate_skill_contract()
    destination = Path(output) if output is not None else root / "plugins/cloud/generated"
    archives = output is not None or not _released(root)
    destination.mkdir(parents=True, exist_ok=True)
    if package_output is None:
        package_output = root / _PACKAGED_SOURCE if output is None else destination / "package"
    package_output = Path(package_output)
    package_output.mkdir(parents=True, exist_ok=True)
    staging = tempfile.TemporaryDirectory(prefix="exomem-packaged-edition-")
    repository = definition["repository"].removeprefix("https://github.com/")
    marketplace = definition["claude_code_marketplace"]
    # The hooked edition is listed in its own marketplace, where it can take the product name.
    claude_code_install = (
        f"run `/plugin marketplace add {marketplace['repository']}`, then "
        f"`/plugin install {definition['name']}@{marketplace['name']}`"
    )
    for edition, (provider, hooked, bundles_server) in _EDITIONS.items():
        # An edition with its own name or listing sets it in the definition.
        identity_override = definition.get("edition_identities", {}).get(edition, {})
        packaged = bool(identity_override.get("packaged"))
        # An unlisted edition stays out of the repository marketplace, where its name would
        # collide with the local plugin's; the Claude Code marketplace lists it instead.
        listed = not packaged and identity_override.get("listed", True)
        release = package_skills.RELEASE_PLACEHOLDER if packaged else None
        target = (Path(staging.name) if packaged else destination) / edition
        if target.exists():
            shutil.rmtree(target)
        target.mkdir()
        # The edition that Claude's plugin directory lists: text alone, in its own words (see directory_edition).
        directory = provider == "claude" and not hooked
        # A server adds the skills of its own install when it serves the packaged edition. With the skills in that
        # committed archive, any two branches that edit a skill would conflict on it.
        if not packaged:
            write = write_antigravity_skills if provider == "antigravity" else _write_skills
            write(target / "skills", release, shared_references=bool(identity_override.get("shared_references")))
            _validate_skill_descriptions(target / "skills")
            if directory:
                directory_edition.shape_skills(target / "skills", workflow_skills.CORE_SKILL_NAME)
            if provider in _OPENAI_LIST_PROVIDERS:
                openai_edition.shape_skills(target / "skills", workflow_skills.CORE_SKILL_NAME)
        # The Claude format holds one copy of the icon, at `.claude-plugin/icon.png`, where the
        # Claude directory reads it; a second copy in `assets/` is what its review reported. Grok Build
        # reads that format too.
        claude_format = provider in ("claude", _GROK_EDITION)
        assets = target / "assets"
        if not claude_format:
            assets.mkdir()
            shutil.copyfile(root / "plugins/cloud/assets/icon.png", assets / "icon.png")
        shutil.copyfile(package_skills.APACHE_LICENSE, target / "LICENSE")
        display_name = identity_override.get("display_name", definition["display_name"])
        # An edition that sits beside another in one marketplace leads with who it is for,
        # so a person choosing between them can tell them apart from the listing alone.
        # Claude listings take a short description; the readme keeps the full one.
        description = "\n\n".join(
            part
            for part in (identity_override.get("lead"), definition["claude_summary"])
            if part
        )
        readme = (
            f"# {display_name}\n\n"
            + (f"{identity_override['lead']}\n\n" if identity_override.get("lead") else "")
            + f"{definition['description']}\n\n"
            "## Getting started\n\n"
            # An unlisted edition installs in Claude Code from its own marketplace, so that
            # route leads, before the upload steps for Claude and Cowork.
            + (
                f"In Claude Code, {claude_code_install}, then sign in through `/mcp`. "
                if hooked and not listed and not packaged
                else ""
            )
            + (
                _numbered(identity_override["getting_started_steps"], identity["version"])
                if identity_override.get("getting_started_steps")
                else f"{identity_override['getting_started']} "
                if identity_override.get("getting_started")
                else "Install the plugin and connect your Evermatter account. Check the account "
                "shown on the sign-in page before approving access. "
                if bundles_server
                else "Connect Evermatter to your assistant first, as a connector or a custom "
                "MCP server for your Evermatter account or your own Evermatter server. "
                "This edition adds lifecycle hooks and skills and bundles no MCP server, so "
                "it uses the Evermatter connection your account already has. Name that connection "
                "Evermatter: the hooks take your involvement level only from a connection with that "
                "name, so a second one for another account does not change it. Install the "
                "Evermatter plugin instead if you have not connected Evermatter. "
            )
            + "Then chat normally. "
            "When something is worth keeping, ask Evermatter to remember it; in a new chat, "
            "ask about what you saved or where you left off.\n\n"
            "For example:\n\n"
            + "".join(f'- "{prompt}"\n' for prompt in definition["default_prompts"])
            + "\nGive the assistant the information to save or name the project you mean. "
            "Evermatter can also help during ordinary work according to your chosen settings. "
            "It does not automatically import every old conversation.\n\n"
            "## Data handling\n\n"
            "MCP tool arguments, including user turns sent to `recall_context`, reach "
            "the authenticated Evermatter service. Reads return authorized account "
            "content; successful writes persist governed memory in that account. "
            + (
                "OAuth selects the account. This package reaches Evermatter only through that admitted MCP "
                "connection. "
                if directory
                else "This package reaches your own Evermatter server through the connection that the command wrote "
                "and, for a file that is saved, through an upload that the connection opens. When a conversation "
                "starts, the message hook asks the Evermatter service on this machine for the session context and "
                "the profile, with the key that the service keeps there. "
                if packaged and provider == "antigravity"
                else "OAuth selects the account. This package reaches Evermatter through that admitted MCP "
                "connection and, for a file that is saved, through an upload that the connection opens. "
                if bundles_server
                else "The connection you added selects the account. This package reaches Evermatter "
                "through that admitted MCP connection and, for a file that is saved, through an upload "
                "that the connection opens. "
            )
            + "It does not import a local vault or share "
            "authorization between accounts. Your AI provider also processes the "
            "conversation and tool results under its policies.\n\n"
            + (directory_edition.WHAT_RUNS if directory else "")
            + _disclosures(definition, OPENAI_LIST if provider in _OPENAI_LIST_PROVIDERS else FULL_LIST)
            + "## Surface support\n\n"
            + (
                "The skills carry the operating rules. This public directory package contains skills "
                "and a remote MCP connection, without scripts or lifecycle hooks.\n\n"
                if directory
                else "Skills and the remote MCP connector carry the portable operating contract. "
            )
            + (
                ""
                if directory
                else "Trusted lifecycle hooks support Codex. Hooks request native MCP activation "
                "rather than injecting a context packet.\n\n"
                if provider == "codex"
                else "An always-on rule and lifecycle hooks support the Antigravity CLI and App. "
                "The rule requests native MCP activation rather than injecting a context packet.\n\n"
                if provider == "antigravity"
                else "Lifecycle hooks support Grok Build. They check saves; recall rests on the "
                "skill and the server's instructions, because no Grok Build hook can add text "
                "before a turn.\n\n"
                if provider == _GROK_EDITION
                else "Trusted lifecycle hooks support Claude Code and Cowork; they do not "
                "run in Claude Chat. Hooks request native MCP activation rather than "
                "injecting a context packet.\n\n"
                if hooked
                else "This public directory package contains skills and a remote MCP "
                "connection, without lifecycle hooks.\n\n"
            )
            + (
                "Automatic recall and capture in Codex need lifecycle hooks, which OpenAI's directory "
                "does not admit. Without them, recall and capture rest on the Skills and the server's "
                "instructions.\n\n"
                if provider == "openai"
                else ""
            )
            + f"## Release notes\n\n{definition['release_notes'][edition]}\n\n"
            + f"Publisher: {definition['author']['name']}.\n\n"
            f"[Documentation]({definition['documentation']}) · "
            f"[Privacy policy]({definition['privacy']}) · "
            f"[Terms of service]({definition['terms']}) · "
            f"[Support]({definition['support']})\n"
        )
        (target / "README.md").write_text(readme, encoding="utf-8", newline="\n")
        if hooked:
            if provider == "antigravity":
                _write_antigravity_hooks(root, target, definition, self_hosted=packaged)
            elif provider == _GROK_EDITION:
                _write_grok_hooks(root, target, definition)
            else:
                # Claude Code names a plugin's tools after the plugin and its server.
                own_tools = "mcp__plugin_{}_{}__".format(
                    *(identity_override.get(key, definition[key]) for key in ("name", "server_key"))
                )
                _write_hooks(
                    root,
                    target,
                    "codex" if provider == "codex" else "claude",
                    account_level=not packaged,
                    level_tools=own_tools if provider == "claude" and bundles_server else None,
                )
                if provider in _OPENAI_LIST_PROVIDERS:
                    openai_edition.shape_hooks(target / "hooks")
            with (target / "README.md").open("a", encoding="utf-8", newline="\n") as stream:
                if provider == "antigravity":
                    stream.write(
                        "\n## Antigravity rule and hooks\n\n"
                        "The hooks were tested on Antigravity CLI 1.6.3. They have not been tested in the App. "
                        "Antigravity CLI 1.5.22 or App 2.38 sends the root conversation key that the "
                        "hooks need. On an older client the hooks do nothing. For an older client, "
                        "create `~/.gemini/config/rules/evermatter.md` with `trigger: always_on` in "
                        "its front matter, put the text of `rules/AGENTS.md` from this archive under "
                        "it, and do not install the plugin, so the rule loads once.\n\n"
                        "The always-on rule, `rules/AGENTS.md`, carries the recall instruction on "
                        "every turn. It tells the assistant to read your saved involvement level "
                        "from `read_instructions` before its first recall or save in a conversation, "
                        "and to recall and save nothing unasked until it has the level. At `off` it "
                        "recalls only when you ask. Your own Antigravity rules, skills and settings come before "
                        "the rule and before any Evermatter reply. A subagent may load the rule too, and disabling "
                        "the plugin removes it.\n\n"
                        "A message hook runs before each call of the model. It adds text only in the root "
                        "conversation, and only what is new there: the level, once it is known and when it "
                        "changes, and a reminder that waited for your next message. "
                        + (
                            "When a conversation starts and the plugin is connected to the Evermatter service of this "
                            "machine, it also adds the session context and your whole profile. "
                            if packaged
                            else ""
                        )
                        + "A tool-result hook reads each "
                        "Evermatter tool result, a subagent's included, to learn your saved level and to see which "
                        "saves landed. A Stop hook acts only when a turn of the root conversation ends with no "
                        "tool call: a cancelled turn, an error, a call limit and a subagent's stop record nothing "
                        "and ask for nothing. It reads what Antigravity's own log of the conversation gained, and "
                        "from `balanced` on it also names files that a subagent wrote and nothing proves kept. A command "
                        "in the background does not silence it. The hooks keep bounded state in "
                        "`~/.gemini/evermatter-hooks`, in a folder for each connection, keyed on the root "
                        "conversation. Hook logs contain metadata only. The commands call `python3` "
                        "with a relative path, so use macOS, Linux or WSL. Evermatter's tools load "
                        "eagerly, which puts their definitions into every request.\n\n"
                        + _HOOK_LEVEL
                        + "Until the first such reply they hold no level and ask for no save. "
                        + (_HOOK_LEVEL_ANTIGRAVITY if packaged else "")
                        + "At `off` they add the level and nothing else. "
                        + _HOOK_CADENCE
                        + " A message from the client itself, such as a task notification, does not count as a typed "
                        "turn. A scheduled prompt can count, because Antigravity gives the hook only its text.\n\n"
                        "When Antigravity shortens a long conversation, the text that the hooks added is gone. They add "
                        "it again before the second model call that follows, because no hook runs before the first. "
                        "The rule stays in force the whole time.\n\n"
                        "In a scripted run (`agy -p`) a reminder leads to a second answer, and both are printed. "
                        "Set `EVERMATTER_CAPTURE_NUDGE_DISABLE=1` for the script to turn the reminders off."
                        + "\n\n## Updating\n\n"
                        + _numbered(identity_override["update_steps"], identity["version"])
                    )
                elif provider == _GROK_EDITION:
                    stream.write(
                        "\n## Grok Build hooks\n\n"
                        "Recall rests on the Evermatter skill and the server's instructions, because "
                        "no Grok Build hook can add text before a turn. The hooks check saves. A prompt "
                        "hook notes that you typed a turn, and adds and stores no text. A "
                        "tool-result hook reads each Evermatter tool result to learn your saved "
                        "level and to see which saves landed. A Stop hook acts only when a turn ends "
                        "normally and no earlier stop hook is running it again. The hooks keep "
                        "bounded state in `GROK_PLUGIN_DATA`, not inside the versioned package. Hook "
                        "logs contain metadata only. The commands run through a shell with "
                        "`python3`, so use macOS, Linux or WSL. Grok Bot and bots built on the xAI "
                        "API do not load plugins; they reach Evermatter through its MCP connection "
                        "and its instructions only.\n\n"
                        "Grok Build also runs the hooks in your Claude Code settings. If Evermatter's "
                        "`install-hook` put hooks there, each check runs twice until you do the step in "
                        "Getting started.\n\n"
                        + _HOOK_LEVEL
                        + _HOOK_CADENCE_NO_TRANSCRIPT.format(
                            saving="the Evermatter skill and the server's instructions"
                        )
                        + "At `maximal` it also asks for a missing save after a substantial reply, within a "
                        "short per-session cooldown. A prompt that Grok Build starts itself, for a schedule, a "
                        "finished background task or a subagent, does not count as a turn."
                        + "\n\n## Updating\n\n"
                        + _numbered(identity_override["update_steps"], identity["version"])
                    )
                elif provider == "codex":
                    stream.write(
                        "\n## Codex lifecycle hooks\n\n"
                        "Codex asks you to trust each hook in `/hooks` the first time, and again after "
                        "every update. The hooks invoke canonical Python scripts directly and "
                        "require a real `python3` executable (`py -3` on Windows) on the "
                        "execution host; Python dependencies are not installed by this package. "
                        "Hooks use only the admitted MCP connection. Retrieval requests context "
                        "activation; capture asks the assistant to preserve governed outcomes. "
                        "Neither bypasses the live server's write policy. A tool-result hook reads "
                        "each Evermatter tool result to learn your saved involvement level and to "
                        "see which saves landed, including saves made from a code-mode script. "
                        "Local hooks inspect the client transcript and workspace metadata for "
                        "cadence and structural continuation, keeping bounded state in "
                        "`PLUGIN_DATA`, not inside the versioned package. Hook logs contain "
                        "metadata only, not prompt or assistant snippets.\n\n"
                        + _HOOK_LEVEL
                        + _HOOK_LEVEL_UNKNOWN
                        + _HOOK_CADENCE
                        + "\n\n## Updating\n\n"
                        + _numbered(identity_override["update_steps"], identity["version"])
                    )
                else:
                    # A packaged edition is outside every marketplace, so it has no install line.
                    install = (
                        ""
                        if packaged
                        else f"To install this plugin in Claude Code, {claude_code_install}. "
                        if not listed
                        else "To install this plugin in Claude Code, run "
                        f"`/plugin install {identity_override.get('name', definition['name'])} "
                        f"--marketplace {repository}`. "
                    )
                    stream.write(
                        "\n## Claude lifecycle hooks\n\n"
                        + install
                        + "On supported Cowork/Claude Code surfaces, trust the plugin's command "
                        "hooks through the normal client approval flow. They invoke canonical "
                        "Python scripts directly and require a real `python3` executable on "
                        "the execution host; Python dependencies are not installed "
                        "by this package. Hooks use only the admitted MCP connection. "
                        "Retrieval requests context activation; capture "
                        "asks the assistant to preserve governed outcomes. Neither bypasses "
                        "the live server's write policy. A tool-result hook reads each Evermatter "
                        "tool result to learn your saved involvement level and to see which saves "
                        "landed. Local hooks inspect the client "
                        "transcript and workspace metadata for cadence and structural "
                        "continuation, keeping bounded state in `CLAUDE_PLUGIN_DATA`, not "
                        "inside the versioned package. Hook logs contain metadata only, "
                        "not prompt or assistant snippets. Hooks do not execute in Claude Chat. "
                        + _HOOK_LEVEL
                        + (_HOOK_LEVEL_LOCAL if packaged else _HOOK_LEVEL_UNKNOWN + _HOOK_LEVEL_CHANGED)
                        + _HOOK_CADENCE
                        + "\n"
                    )
        if provider == "codex":
            shutil.copyfile(root / "plugins/cloud/assets/icon-small.png", assets / "icon-small.png")
            codex_manifest = target / ".codex-plugin/plugin.json"
            codex_manifest.parent.mkdir()
            codex_manifest.write_bytes(_json_bytes(_codex_manifest(definition, identity, display_name)))
            # Codex reads the same fixed HTTP connection as Claude; OAuth runs through the client.
            (target / ".mcp.json").write_bytes(
                _json_bytes(
                    {
                        "mcpServers": {
                            identity_override.get("server_key", definition["server_key"]): {
                                "type": "http",
                                "url": identity_override.get("resource", definition["resource"]),
                            }
                        }
                    }
                )
            )
        elif provider == "antigravity":
            (target / "plugin.json").write_bytes(
                _json_bytes(_antigravity_manifest(definition, release or identity["version"], display_name))
            )
            resource = identity_override.get("resource", definition["resource"])
            (target / "mcp_config.json").write_bytes(_antigravity_mcp_config(definition, resource))
            rules = target / "rules"
            rules.mkdir()
            # No front matter: Antigravity loads `rules/AGENTS.md` as an always-on plugin rule. A named
            # rule would need `trigger: always_on` and would load the same text a second time.
            (rules / "AGENTS.md").write_text(_antigravity_rule(), encoding="utf-8", newline="\n")
        elif provider in ("claude", _GROK_EDITION):
            # The directory reads a plugin's name, one-line description, author and links from
            # `plugin.json`, its description from the readme and its server address from `.mcp.json`.
            manifest = {
                "name": identity_override.get("name", definition["name"]),
                "displayName": display_name,
                "description": definition["one_liner"] if directory or provider == _GROK_EDITION else description,
                "version": release or identity["version"],
                "author": definition["author"],
                "homepage": definition["homepage"],
                "repository": definition["repository"],
                "privacyPolicyUrl": definition["privacy"],
                "supportUrl": definition["support"],
                "documentationUrl": definition["documentation"],
                "termsOfServiceUrl": definition["terms"],
                "icon": "./.claude-plugin/icon.png",
                "license": definition["license"],
                "keywords": definition["keywords"],
            }
            path = target / ".claude-plugin/plugin.json"
            path.parent.mkdir()
            # The Claude directory shows the plugin's logo only from .claude-plugin/icon.png, and its
            # review reports a second copy under `assets/`: the plugin keeps this one.
            shutil.copyfile(root / "plugins/cloud/assets/icon.png", path.parent / "icon.png")
            _validate_claude_manifest(manifest)
            path.write_bytes(_json_bytes(manifest))
            # The server key, the plugin name and the address changed together in one release
            # (rename-agent-surfaces-to-evermatter D6, D7), so a Cloud user signs in once.
            if bundles_server:
                server_key = identity_override.get("server_key", definition["server_key"])
                resource = identity_override.get("resource", definition["resource"])
                (target / ".mcp.json").write_bytes(
                    _json_bytes({"mcpServers": {server_key: {"type": "http", "url": resource}}})
                )
            # Every Claude edition meets the install rule the reviewers apply, hooked or not.
            _refuse_mutable_install(target, "Claude edition")
            if not hooked:
                _validate_claude_directory(target, identity_override.get("max_text_bytes"))
        else:
            from .cloud_plugin_evals import directory_cases

            shutil.copyfile(root / "plugins/cloud/assets/icon-small.png", assets / "icon-small.png")
            interface = {
                "displayName": definition["display_name"],
                "shortDescription": definition["short_description"],
                # The portal shows this text to its reviewer, who asks whether the product records
                # or identifies other people; the readme lists the tools.
                "longDescription": f"{definition['description']}\n\n{definition['recordings']}",
                "developerName": definition["author"]["name"],
                "category": "Productivity",
                "defaultPrompt": definition["default_prompts"],
                "capabilities": ["Read", "Write"],
                "websiteURL": definition["homepage"],
                "supportURL": definition["support"],
                "privacyPolicyURL": definition["privacy"],
                "termsOfServiceURL": definition["terms"],
                "composerIcon": "./assets/icon-small.png",
                "logo": "./assets/icon.png",
            }
            manifest = {
                "$schema": _SCHEMA_BASE + "plugin.schema.json",
                "name": definition["name"],
                "version": identity["version"],
                "description": definition["description"],
                "author": definition["author"],
                "homepage": definition["homepage"],
                "repository": definition["repository"],
                "license": definition["license"],
                "keywords": definition["keywords"],
                "extensions": {
                    "com.openai": {
                        "interface": interface,
                        "review": {
                            "test_cases": directory_cases(root),
                            "commerce": False,
                            "commerce_description": (
                                "Connects an existing account. No sales, checkout, "
                                "subscription initiation or upgrade promotion in the plugin."
                            ),
                        },
                        "publication": {
                            "countries": [],
                            "release_notes": definition["release_notes"][edition],
                        },
                    }
                },
            }
            (target / "plugin.json").write_bytes(_json_bytes(manifest))
            (target / "mcp.json").write_bytes(
                _json_bytes(
                    {
                        "$schema": _SCHEMA_BASE + "mcp.schema.json",
                        "mcpServers": {
                            definition["server_key"]: {
                                "type": "streamable-http",
                                "url": definition["resource"],
                                "extensions": {"com.openai": {"auth": definition["openai_auth"]}},
                            }
                        },
                    }
                )
            )
            _validate_openai(root, target)
        if provider in _OPENAI_LIST_PROVIDERS:
            openai_edition.refuse_unlisted(target)
        if packaged:
            _leave_scripts_to_the_server(target)
        if packaged or archives:
            _zip_tree(target, (package_output if packaged else destination) / f"{edition}.zip")
    gemini = destination / "gemini"
    if gemini.exists():
        shutil.rmtree(gemini)
    _build_gemini_edition(definition, identity["version"], gemini)
    if archives:
        _zip_tree(gemini, destination / "gemini.zip")
    if output is None:
        # The gallery crawler reads the root manifest; it is the archive's manifest, byte for byte.
        shutil.copyfile(gemini / GEMINI_MANIFEST, root / GEMINI_MANIFEST)
        (root / CODEX_MARKETPLACE).parent.mkdir(parents=True, exist_ok=True)
        (root / CODEX_MARKETPLACE).write_bytes(_codex_marketplace(definition))
    staging.cleanup()
    files = {
        path.relative_to(destination).as_posix(): _sha256(path.read_bytes())
        for path in sorted(destination.rglob("*"))
        if path.is_file() and path.name != "release.json"
    }
    release = {**identity, "files": files}
    if archives:
        (destination / "release.json").write_bytes(_json_bytes(release))
    return release


def check_packages(root: Path, output: Path | None = None, *, published: bool = False) -> dict:
    """Compare the committed packages with a fresh build.

    Between two releases the archives hold the last release, which the tree has since passed, so they are left out.
    ``published`` checks them too: it asks whether the archives that a person submits are this tree's own.
    """
    root = Path(root)
    actual = Path(output) if output is not None else root / "plugins/cloud/generated"
    issues: list[str] = []
    # A custom output keeps packaged editions in its `package/` folder, which the tree
    # comparison covers; the repository keeps them in the package source.
    actual_package = root / _PACKAGED_SOURCE if output is None else None
    with tempfile.TemporaryDirectory(prefix="exomem-cloud-check-") as temporary:
        expected = Path(temporary) / "generated"
        expected_package = Path(temporary) / "package"
        try:
            build_packages(root, expected, expected_package if actual_package else None)
        except FileNotFoundError as error:
            name = Path(error.filename).name if error.filename else "build resource"
            return {"ok": False, "issues": [f"missing input: {name}"]}
        actual_entries = list(actual.rglob("*")) if actual.exists() else []
        expected_directories = {
            path.relative_to(expected).as_posix() for path in expected.rglob("*") if path.is_dir()
        }
        for path in actual_entries:
            name = path.relative_to(actual).as_posix()
            if path.is_symlink():
                issues.append(f"symlink: {name}")
            elif path.is_dir() and name not in expected_directories:
                issues.append(f"extra: {name}/")
        actual_files = {
            path.relative_to(actual).as_posix(): path
            for path in actual_entries
            if path.is_file() and not path.is_symlink()
        }
        expected_files = {
            path.relative_to(expected).as_posix(): path
            for path in expected.rglob("*")
            if path.is_file()
        }
        last_release = (
            {name for name in expected_files if "/" not in name}
            if output is None and not published and _released(root)
            else set()
        )
        for name in sorted((actual_files.keys() | expected_files.keys()) - last_release):
            if name not in actual_files:
                issues.append(f"missing: {name}")
            elif name not in expected_files:
                issues.append(f"extra: {name}")
            elif actual_files[name].read_bytes() != expected_files[name].read_bytes():
                issues.append(f"drift: {name}")
        packaged = sorted(
            edition
            for edition, identity in _definition(root).get("edition_identities", {}).items()
            if identity.get("packaged")
        )
        for edition in packaged if actual_package else ():
            built = actual_package / f"{edition}.zip"
            if not built.is_file():
                issues.append(f"missing: {built.relative_to(root).as_posix()}")
            elif built.read_bytes() != (expected_package / f"{edition}.zip").read_bytes():
                issues.append(f"drift: {built.relative_to(root).as_posix()}")
        if actual_package:
            published = root / GEMINI_MANIFEST
            if not published.is_file():
                issues.append(f"missing: {GEMINI_MANIFEST}")
            elif published.read_bytes() != (expected / "gemini" / GEMINI_MANIFEST).read_bytes():
                issues.append(f"drift: {GEMINI_MANIFEST}")
            marketplace = root / CODEX_MARKETPLACE
            if not marketplace.is_file():
                issues.append(f"missing: {CODEX_MARKETPLACE.as_posix()}")
            elif marketplace.read_bytes() != _codex_marketplace(_definition(root)):
                issues.append(f"drift: {CODEX_MARKETPLACE.as_posix()}")
        if output is None:
            built = package_skills.render_shipped_markdown(
                (package_skills._SKILL_SRC / "references" / upload_block.REFERENCE_NAME).read_text(encoding="utf-8")
            )
            issues.extend(f"upload block drift: {name}" for name in upload_block.stale_copies(
                root / "plugins", built, without_block=directory_edition.FILE_ROUTES))
        # Release recovery uploads each named archive; a name for a file the build does
        # not make would fail only when a release is cut.
        definition = _definition(root)
        for name in (
            *definition.get("release_assets", {}),
            *definition.get("release_asset_aliases", {}),
        ):
            if not (expected / name).is_file():
                issues.append(f"release asset without a built file: {name}")
    return {"ok": not issues, "issues": issues}

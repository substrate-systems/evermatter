"""The Claude directory edition's own shape of the core skill.

Claude's plugin directory accepts scripts only from Verified organizations. It also refuses a plugin that installs a
package, or that reads a credential which it could send away. So this edition ships text alone: no script, no shell
command, no environment variable and no upload ticket or key to use. An assistant with this edition keeps text in the
call itself and an attached file through its handle. The person sends every other file: on the page of a link that the
save's reply gives, or on their Home page. The edition also leaves out what only a personal server, a hook or the local
command line can do, because it connects to Evermatter Cloud alone.

The directory's policy also bars a plugin that pulls its behavioural instructions from elsewhere. The rules ship in this
edition's skills, so it drops the scaffold's fallback that reads them from the server, and says what the server's
reply holds: the person's saved settings. A method that the person saved is their own note, used within their request.
Every other edition keeps the scaffold's text.

Each rewrite names the text that it replaces. A scaffold edit that moves this text stops the build, so the edition
never ships half rewritten.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import capture_sweep, domain_profiles, file_routes, positions, standing_rules, table_calls

#: Every place where this edition may hold a file. The directory refuses a long list of files: scripts, programs,
#: package-manager and build files, hooks, commands, agents, settings and more. A closed list of places refuses them
#: all, with a kind that the directory adds later. Add a place only after a look at the directory's rules.
_PLACES = re.compile(
    r"README\.md|LICENSE|\.mcp\.json|\.claude-plugin/(?:plugin\.json|icon\.png)"
    r"|skills/[a-z0-9-]+/(?:SKILL\.md|project-keys\.yaml|references/[a-z0-9-]+\.md)"
)
#: A name that Windows keeps for a device, so the file cannot exist there.
# nosemgrep: ep-word-search -- closed set of device names that Windows fixes, not a vocabulary.
_DEVICE_NAME = re.compile(r"(?:^|/)(?:con|prn|aux|nul|com\d|lpt\d)(?:\.[^/]*)?(?:/|$)")
_PNG = b"\x89PNG\r\n\x1a\n"
#: How a script, a compiled program or an archive starts: `#!`, Windows, Linux, macOS (three forms), WebAssembly, ZIP, `ar`.
_PROGRAM_STARTS = (
    b"#!", b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\x00asm", b"PK\x03\x04",
    b"!<arch>",
)

#: A package launcher or installer. The directory holds a version for a reviewer even when the package is pinned.
# nosemgrep: ep-word-search, ep-lexical-intent -- closed set of package launchers for a submission lint, not a vocabulary.
_INSTALL = re.compile(
    r"\b(?:uvx|npx|bunx|pipx)\s+\S|\b(?:pip3?|uv|npm|pnpm|yarn|brew|cargo|gem)\s+(?:tool\s+)?(?:install|add|run)\b"
    r"|\bnpm\s+i\b|\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|da|z)?sh\b"
    r"|\b(?:pnpm|yarn)\s+dlx\b|\bgit\s+clone\b|/plugin\s+(?:marketplace|install)\b"
    # A line that changes where a package manager gets its packages.
    r"|\bregistry\s*=\s*[\"']?https?:|--(?:extra-)?index-url\b|--registry\b|\b(?:npm|pip3?|yarn)\s+config\s+set\b"
)
#: A shell command. A fence may hold only the three kinds of example that the skills show. A program name counts where
#: a command starts: at the start of a line or of inline code, with an argument behind it.
# nosemgrep: ep-word-search, ep-lexical-intent -- closed set of shell programs for a submission lint, not a vocabulary.
_SHELL = re.compile(
    r"(?m)^[ \t>]*(?:`{3,}|~{3,})[ \t]*(?!(?:markdown|json|yaml)[ \t]*$)[^\s`~].*$"
    r"|(?:`|^[ \t]*(?:\$[ \t]+)?)(?:sudo|(?:ba|da|z)?sh|curl|wget|chmod|mktemp|pwsh|powershell|osascript)[ \t]+[^\s`]"
    r"|`(?:export|source|eval|cat|cp|mv|rm|cd|echo|printf|mkdir|python3?|node|perl|ruby|git|gh|docker|ssh|tar|unzip)[ \t]+[^\s`]"
    r"|^[ \t]*\$[ \t]+\S|\bsh[ \t]+-c\b|\|[ \t]*(?:ba|da|z)?sh\b|\b[\w-]+\.(?:sh|bash|zsh|ps1|bat|cmd)\b"
)
#: A value that comes from the environment, or the name of a setting that is read there.
# nosemgrep: ep-word-search, ep-lexical-intent -- the spellings of an environment read, for the same lint.
_ENVIRONMENT = re.compile(
    r"\$\{?[A-Z_][A-Z0-9_]*\b|(?m:^|(?<=[\s`(]))[A-Z][A-Z0-9_]*=['\"$<]|\bEVERMATTER_[A-Z][A-Z_]*"
    r"|\benvironment\s+variables?\b|\bos\.environ\b|\bprocess\.env\b|\bgetenv\b"
)
#: A credential to hold, pass on or fill in. A `continuity` token or a review token names a state, so it passes.
# nosemgrep: ep-word-search, ep-lexical-intent -- closed set of credential carriers for the same lint.
_CREDENTIAL = re.compile(
    r"(?i:(?:\bbearer|\bupload\s+ticket|\bapi[ _-]?key|\b(?:access|refresh|auth)[ _-]token)\b)|\b(?:send|fetch)\.(?:ticket|url)\b"
    r"|\bTICKET\b|(?i:<(?:upload[ _-])?(?:token|ticket|secret|password)>)|\b(?:issued|authorization_session)_credential\b"
    r"|--authorization-session-fd\b|\bX-[\w-]*Authorization\b|\bAuthorization:|\"(?:headers|headersHelper|env)\"\s*:"
)
#: Claude Code reads the file behind such a reference into the prompt, for example `@.env`.
_HIDDEN_FILE = re.compile(r"@(?:[\w~./-]*/)?\.")
#: A step that rests on the uploader of the other editions. The text may only tell the assistant never to take it.
_UPLOADER = re.compile(r"`upload_files\(|(?<!ever pass )(?<!ever pass\n)`upload=\{path\}`")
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
    ("must show no shell command", _SHELL),
    ("must read nothing from the environment", _ENVIRONMENT),
    ("must handle no credential", _CREDENTIAL),
    ("must read no hidden file", _HIDDEN_FILE),
    ("must send no file with an uploader that it does not ship", _UPLOADER),
)

#: How a file is kept in this edition. It takes the place of the whole upload-block reference and keeps its name,
#: because the server's replies and tool descriptions send a reader to "the skill's upload-block reference".
FILE_ROUTES = """# Upload block

This plugin has no upload block and no other uploader, and it runs no command. Read this when a file has no file
handle, or when a server reply or a tool description names the upload block.

## Keep a file

A payment card number, a card security code, a PIN, a password, a login code or a live key stays out until the person asks to keep it.
Then keep it, and say in your answer that every app signed in to this memory as its owner can read it.
This plugin cannot take a kept file back. When the person wants a code hidden, keep a copy with it covered, or save the
facts alone.

Take the first route that fits the file.

1. **Text**, such as a text file or a report that you wrote. Put the whole text in the call, word for word:
   - For material to reason from, call `save_source` with `title`, `source_kind` and `content`. A Source page keeps the
     words, not the file.
   - For proof or a finished report, call `save_evidence` with `scope`, `category`, `text` and `name`. Evermatter keeps a
     text file with that name.

   Evermatter takes payment card numbers and some long keys out of the text, and the reply says so. It does not find every
   secret, and it keeps a short password as written. When you cannot send the text whole, take route 3.
2. **A file that the client gave you a handle for.** Call `save_source` or `save_evidence` with the handle in `files`,
   up to eight in one call. On Evermatter Cloud, `upload_files` takes no handle.
3. **Every other file**: a binary file with no handle, a file on a disk, or text that is too long for a call. You
   cannot send it, but the person can, by a link as the next section says.

Never pass `upload={path}`, and never call `upload_files`. Both open an upload for an uploader that this plugin does
not have. Never encode a file as text to get round this.

## Give the person a link

1. Make the link now, in the same turn: a link that you only offer keeps nothing. Call `save_source` or
   `save_evidence` with an empty `upload`, written `upload={}`, and the save's usual arguments.
2. In the same answer, give the person the reply's `page` link and say that the file is not kept yet. They open it on
   the device that has the file, and pick the file there. The link takes one file, and it works for a limited time.
3. When the person says that the file is sent, do the reply's `status` step. The file is kept only when that step
   reads `saved`. When its answer holds `next`, do that step too.
4. When the person wants the link to stop working and no file came by it, call
   `cancel_uploads(uploads=["<the reply's status name>"])`.

When the reply holds no `page`, no upload was opened. Then, and for a file that the link's page finds too large, give
the person the Home link.

## Give the person the Home link

1. Say plainly that the file is not kept yet, and that this plugin cannot send it.
2. Take the `home_url` of the save's reply. Without one, call `observe_transfer(action="import_handoff")`. In
   `routes`, take the `home_url` of the entry whose `kind` is `browser`. Skip the `cli` entry: it needs a program that
   this plugin does not ship.
3. Give the person that link. It opens their
   """ + file_routes.ON_HOME + """ the file.
4. When they say that they added it, follow [importing](importing.md) from step 2 of its flow. Say that the file is
   """ + file_routes.WHEN_FILED + """. The page keeps each file as a Source, also when it is proof.

If the call fails, say that the file is not kept, and that the person can add it on their Evermatter Home page.

## A reply that carries `send` values

A reply with `send` values means that an upload was opened for an uploader, and nothing was kept.

1. Do not say that the file is saved.
2. Do not use the values, show them or write an uploader for them.
3. When the reply also holds a `page` link, give the person that one and make no second call. Else keep the file by a
   route of "Keep a file" above, and leave the open upload alone: it ends by itself.
"""
_NO_HANDLE = """## Keep a file that has no file handle

When the client hands you a file handle, pass it in `files` of `save_source` or `save_evidence` and skip this section.

This plugin cannot send a file from a disk. It has no upload block and runs no command. So never pass
`upload={path}`, and never call `upload_files`. [The upload-block reference](upload-block.md) says what to do instead:

- Send a text file or your own report as text, whole and unchanged.
- For any other file, call `save_source` or `save_evidence` with an empty `upload`. In the same answer, give the person
  the reply's `page` link and say that the file is not kept yet. They pick the file there.
- When the reply holds no `page` link, give the person their Home link. They add the file there.
- When a reply carries `send` values, nothing was kept.

A chat app often sends a re-encoded copy of a photo without its camera metadata. When the capture time or place
matters, give the person a link for the original file.

"""
_NO_SESSIONS = """## Authorization sessions

An authorization session gives one verified principal more access for a limited time. The client must keep the
session's key outside the conversation, and this plugin has no place for one. So call no `session.<action>`
operation, and never ask the user for such a key. `access.grant`, `access.revoke` and `access.declare` need a
session: tell the owner that this plugin cannot use them, and change nothing.

"""
_CLOUD_IMPORT = """## Cloud prerequisites

Call `observe_transfer(action="import_handoff")` first. In `routes`, take the `home_url` of the entry whose `kind` is
`browser`. It opens the person's
""" + file_routes.ON_HOME + """ files, a folder,
a ZIP or an export. Skip the `cli` entry: it needs a program that this plugin does not ship. `open_import` shows an
import that is not finished yet: read its progress first and agree with the person whether to continue it.
Run no command for an import, install nothing, and never upload a folder's files yourself.

"""
#: The shared step fetches a file with the packaged block, which this edition does not ship, so it keeps the link alone.
_RECOVER = """## Recover a stored original

1. Call `download_files(pages=["<title of the stored file or its page>"])`, up to eight pages.
2. A file has no link when the reply gives none, or gives a `link` that is not a web address, such as a
   blocked-credential notice. Never pass such a value on. Name the page, say that this file has no link, and say what
   the person can do: on Evermatter Cloud, "Export everything" under "Your data" on their Home page holds every
   stored original, when Home offers it; on a personal server, the reply's `path` names the file in their memory
   folder.
3. Otherwise give the person the reply's link. It opens while they are signed in: if it asks for sign-in, they sign
   in, and only if the download does not start do they open the link again. This plugin has no download step, also
   when a reply names one. Never use or show the reply's `fetch` values. When a link fails, read `if_transfer_fails`
   in the reply before you report it. Evermatter answered the call, so never report it as down.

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
_CLOUD_FLOW = """1. Give the person the `home_url` of the `browser` route. They add the files there. When the page says that
   the files do not fit, tell the person, and keep the source folder.
"""


#: The readme's account of what the edition does on the person's machine, which the directory checks against the files.
WHAT_RUNS = """## What runs, reads and sends

- **Runs:** nothing. The plugin holds text, settings and an icon. It has no script and no hook, shows no
  command to run and installs nothing.
- **Reads:** nothing by itself. The skills tell the assistant what to keep from your chat. The assistant reads only what
  you share with it or let it open in your client. The plugin asks for no password and no key.
- **Sends:** everything goes through the MCP connection that you signed in to. That is text from the chat and each file
  that your client attaches to a save. It goes because you ask, or, while silent saving is on in your Evermatter
  settings, without being asked: a receipt that you share, for example, or a report that it writes for you.
- **Does not send:** a file that your client cannot attach. The assistant tells you that the file is not kept yet, and
  gives you a link to a page where you pick the file and send it yourself, or the link to your Evermatter Home page,
  where you add it. `upload_files` in the list below serves other Evermatter editions. One of those, on the project's
  GitHub page, can send such a file itself.
- **Writes:** nothing on your machine by itself. The assistant can keep working notes in your client's own files.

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
        (r"With no file handle, call\n`save_evidence\(scope=\.\.\., category=\.\.\., upload=\{path\}\)` for a file on a "
         r"disk you reach, and send\nit\. Only for a file the user alone has, use `upload=\{\}` and give them its `page` link\.",
         "With no file handle, call\n`save_evidence(scope=..., category=..., upload={})` and give the user its `page` "
         "link. Where the reply has\nnone, [upload block](references/upload-block.md) says how the file is kept."),
        (r"`save_evidence`, `upload_files`, `cancel_uploads`, `download_files`,",
         "`save_evidence`, `observe_transfer`, `cancel_uploads`, `download_files`,"),
        (r"\[upload block\]\(references/upload-block\.md\) to send a file;",
         "[upload block](references/upload-block.md) for a file with no file handle;"),
        # Only a hook reports a checkpoint controller, and this edition ships none.
        (r"(?s)When a configured native hook reports a checkpoint controller, .*?unavailable states\.\n\n", ""),
    ),
    "references/upload-block.md": ((r"(?s)\A.*\Z", FILE_ROUTES),),
    "references/tools.md": (
        (r"Use the upload flow below when the owner has the file elsewhere\.",
         "When the owner attached the file and\n   you hold its handle, keep it with `save_source(files=[...])` and use "
         "the path in the receipt. The Home\n   page unpacks a ZIP, so a pack that is added there cannot be installed."),
        (_section("Keep a file that has no file handle"), _NO_HANDLE),
        (r"Save it with the person's own browser\n   \(the next section\), or save the text",
         "Ask the person for the text or the file,\n   or save the text"),
        (_section("Save a video by its address"), ""),
        (_section("Save the media behind a link"), ""),
        (r"(?m)^\| Open, check, rotate or close a governed session \|.*\n", ""),
        (_section("Recover a stored original"), _RECOVER + "\n"),
    ),
    "references/importing.md": (
        (_section("Cloud prerequisites"), _CLOUD_IMPORT),
        (r"(?ms)^1\. Send the files to the server\..*?(?=^2\. Wait until the import)", _CLOUD_FLOW),
        # Evermatter Cloud takes no archive in a call, so no upload is ever there to name.
        (r", or\n   with an uploaded archive `arguments=\{\"upload\": \"<token>\"\}`\. Never pass both\. Add", ". Add"),
        (r"A repeat with the same `upload` or `path` carries on", "A repeat with the same `path` carries on"),
        (r"must be fixed, packed and uploaded again", "must be fixed, packed and added again on the Home page"),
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
        # Only a hook reports a checkpoint controller, and this edition ships none.
        (r"(?ms)^### Native checkpoint controller\n.*?(?=^##+ |\Z)", ""),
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
        (r", and `upload=\{path\}` on either save for a file on disk when the client has no file handles \|",
         ". A file with no handle: [the upload-block reference](upload-block.md) |"),
        (r" \(with `upload=\{path\}` for a file on disk when\n  the client has no file handle\), not a general note\.",
         " (for a file with no\n  handle, see [the upload-block reference](upload-block.md)), not a general note."),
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
        (r"or a file on your disk as `upload=\{path\}` \(\[tools\]\(tools\.md\)\)\.",
         "or follow\n[the upload-block reference](upload-block.md) for a file with no handle."),
    ),
    "references/governance.md": (
        (_section("Authorization sessions"), _NO_SESSIONS),
        # These three need a session. `governance.grant_standing` and `governance.revoke_standing` do not.
        (r"(?m)^\| Grant bounded access with a token that Evermatter issued \|.*\n", ""),
        (r"(?m)^\| Withdraw a session grant \|.*\n\| Declare a purpose \|.*\n", ""),
    ),
    "references/page-types.md": (
        (r"\nor `EVERMATTER_FILENAME_STYLE`\. The server", ".\nThe server"),
    ),
    "references/audit-checks.md": (
        (r"; `evermatter store-mode status` names them on the host\.", "."),
        (r"point them to \"Keep a voice\": `evermatter enroll-speaker --name <name> --voice <voice id>` or the terminal Home\.",
         "say that they do it on the machine that runs Evermatter."),
        (r"`EVERMATTER_OWNERSHIP_ROTATION_DAILY` sets it, and `0` turns it off", "a server setting"),
        (r"beyond `EVERMATTER_STALE_AGE_DAYS`, default 365\)", "beyond a server limit, 365 days by default)"),
        (r"at most `EVERMATTER_STALE_MAX_ACCESS`, default 1\)", "at most once by default)"),
        (r"at most `EVERMATTER_STALE_MAX_INBOUND`, default 1\)", "at most one by default)"),
        (r"`EVERMATTER_DISABLE_RELEVANCE_CHECK` gates the access signal\.", "A server setting can turn the access signal off."),
    ),
    "project-keys.yaml": (
        (r"Set the key, or the environment\n# variable EVERMATTER_FILENAME_STYLE, to choose one; the environment wins, and\n"
         r"# `evermatter doctor` shows the style in force and where it came from\.", "Set the key to choose one."),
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
        (r"With no file handle, use `upload=\{path\}` for a file on a disk that you reach, or `upload=\{\}` for one that only the "
         r"user has, in place of `files` \(\[tools\]\([^)]*\)\)\.",
         "With no file handle, follow [the upload-block reference](../evermatter/references/upload-block.md)."),
        (r"at a terminal \(`evermatter voice-prints on`\)\.", "on the machine that runs Evermatter."),
        (r"Once it is on and this release stores prints \(the answer of that command says so\), a voice",
         "Once it is on and this release stores prints, a voice"),
        (r", with \"Keep a voice\": `evermatter enroll-speaker --name <name> --voice <voice id>` or the terminal Home, which "
         r"renames it", " on that machine, which renames it"),
        # Evermatter Cloud lists no tool that searches videos.
        (r" Also when they ask, with no link, what a video, a channel .*? does not answer\.", ""),
        (r", or asks what public videos say about a subject\.", "."),
        (_section("What videos say about a subject"), ""),
    ),
    "evermatter-capture": (
        (r"For a goal you offer as a profile line, follow the timing in the profiles block before saving automatically\.",
         _GOAL_TIMING),
        (r"in the turn it arrives, or with no file handle `upload=\{path\}` for a file on a disk that you reach and "
         r"`upload=\{\}` for one that only the user has \(\[tools\]\([^)]*\)\), and put",
         "in the turn it arrives, or [the route for a file with no handle](../evermatter/references/upload-block.md), and put"),
    ),
    "evermatter-ingest": (
        (r"With no file handle, use `upload=\{path\}` for a file on a disk that you reach, or `upload=\{\}` for one that only the "
         r"user has, on the same save \(\[tools\]\([^)]*\)\)\. Never "
         r"retype a file\.",
         "With no file handle, follow [the upload-block reference](../evermatter/references/upload-block.md). Never shorten "
         "or reword a file's text."),
        (r"For a video link, first follow \[Save a video by its address\].*?\[Save the media behind a link\][^:]*: the person "
         r"runs `evermatter save` on their own machine, .*? its comments\.",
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
    """Rewrite the built skills for the directory, which admits text and no script."""
    skill = skills / core
    for name, rewrites in _REWRITES.items():
        _rewrite(skill / name, name, rewrites)
    for path in sorted(skills.glob("*/SKILL.md")):
        if path.parent.name != core:
            extra = _SINGLE_REWRITES.get(path.parent.name, ())
            _rewrite(path, f"{path.parent.name}/SKILL.md", _WORKFLOW_REWRITES + extra)


def _text_of(name: str, data: bytes) -> str:
    """The text of one file, or a refusal of content that is not text."""
    if data.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(_PROGRAM_STARTS):
        raise ValueError(f"Claude directory edition must hold no script or program: {name}")
    if b"\0" in data:
        raise ValueError(f"Claude directory edition must hold plain text: {name} has a NUL byte")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"Claude directory edition must hold UTF-8 text: {name}") from error


def refuse_barred(package: Path, max_text_bytes: int | None = None) -> None:
    """Refuse a package that Claude's plugin directory would refuse, or whose text needs what the edition lacks.

    The rewrites above only know the passages that they name. This reads the whole package, so neither a new file nor
    a new passage of the scaffold can bring a refused thing back.
    """
    text_bytes = 0
    for path in sorted(package.rglob("*")):
        if not path.is_file():
            continue
        name = path.relative_to(package).as_posix()
        if not _PLACES.fullmatch(name) or _DEVICE_NAME.search(name):
            raise ValueError(f"Claude directory edition admits no {name}")
        data = path.read_bytes()
        if path.suffix == ".png":
            if not data.startswith(_PNG):
                raise ValueError(f"Claude directory edition admits only a PNG image as {name}")
            continue
        text_bytes += len(data)
        text = _text_of(name, data)
        for rule, pattern in _BARRED:
            found = pattern.search(text)
            if found:
                raise ValueError(f"Claude directory edition {rule}: {name} holds {found.group(0)!r}")
    if max_text_bytes is not None and text_bytes > max_text_bytes:
        raise ValueError(
            f"Claude directory edition holds {text_bytes} bytes of non-image files; "
            f"the directory admits at most {max_text_bytes}"
        )

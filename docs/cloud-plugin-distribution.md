<!-- authority:non-specification -->

# Evermatter Cloud plugin operations

Claude and OpenAI packages use the same hand-authored skill and workflow files
under `src/evermatter/_scaffold/_Schema/`. `plugins/cloud/definition.json` contains
public identity and listing URLs. The existing Cloud MCP/OAuth connection serves
the `product-cloud` surface. Self-hosted Claude Code remains the separate
`plugins/claude-code` package; historical Hosted Alpha packages are not current
Cloud distributions.

## Build and check

From a checkout with the pinned project uv available:

```bash
uv run --frozen python scripts/cloud-plugin.py build
uv run --frozen python scripts/cloud-plugin.py check
uv run --frozen python -m pytest -q tests/test_cloud_plugins.py tests/test_cloud_plugin_evals.py tests/test_package_skills.py
uv run --frozen python scripts/validate-public-artifacts.py --repository
```

Output is `plugins/cloud/generated/`: Claude's fixed HTTP `.mcp.json` and
`.claude-plugin/plugin.json`, OpenAI's portable Agent Plugins 1.0 `plugin.json`
and `mcp.json`, complete canonical skills, public assets, one deterministic ZIP
per edition, and `release.json`. Check regenerates into temporary storage and rejects drift,
missing/extra files and symlinks. Only a release writes the ZIPs and `release.json`: the build replaces them
when the project version changes, and leaves them alone until then. The release rebuilds them and compares
before it tags. On main they can be newer than the published ones, so run `readiness` from a release tag. To
build the ZIPs of your own tree, pass `--output <folder>`. A valid bundle is not proof of native behaviour.

Claude has three editions. The directory edition, `generated/claude`, contains
skills, the remote MCP connection, the icon, README and LICENSE, and runs nothing. The Claude
directory accepts scripts, programs and command hooks only from Verified organizations. It also refuses
code or instructions from outside the plugin, text that reads a credential, and even a pinned package
launcher. So `directory_edition.py` gives this edition its own text. The edition ships no uploader:
the assistant keeps text in the call and an attached file through its handle, and the person adds every
other file on their Home page. `references/upload-block.md` keeps its name, because server replies name it,
and says this. No skill reads its rules from the server.

The build checks the whole edition in `refuse_barred` and names the file when it fails. It fails when:

- a file stands outside the closed list of places, `_PLACES`, or is not UTF-8 text or the PNG icon;
- the text holds a shell code block or another known form of a command, an environment variable, a credential to pass on, a package or plugin
  install, a call for the server's rules, or a command of a program that the edition does not ship;
- a scaffold edit moves a passage that the edition rewrites.

The check knows forms, not meaning: a command in a plain sentence or in a block without a language can pass. Read the
changed text yourself before a release.

To admit a new file, add its place to `_PLACES` after you read the directory's current rules.
`claude plugin validate --profile directory --strict` does not replace this check: it runs only a part of the
directory's checks. The readme says what the plugin runs, reads, sends and writes: keep that section true.

The hooked edition, `generated/claude-hooks`, is named `evermatter` like the
directory edition. Claude Code installs it from the separate marketplace
`substrate-systems/evermatter-plugins` (`/plugin install evermatter@evermatter`),
whose one entry points at this folder on the main branch. It stays out of this
repository's marketplace, where `evermatter` names the local plugin; `listed: false`
in its identity makes its README give the `evermatter-plugins` install commands. In Claude and Cowork, the release asset
`evermatter-claude-hooks.zip` uploads as a plugin. It registers the release-owned retrieval, tool-result, capture
and continuation hooks through `hooks/hooks.json`. The adapter copies canonical
scripts byte-for-byte, passes `--client claude` and a writable plugin-local
state home, and uses `--activation-mode mcp` for retrieval/capture. The hooks
delegate to the client's admitted MCP connection; they do not read local
service credentials or directly inject a compiler packet. Exec-form registrations
invoke the canonical Python scripts directly and require a real `python3`
executable on a supported, normally trusted execution surface. They do not
run in Claude Chat. Skills remain the same portable operating contract.

The connector edition, `generated/claude-connector-hooks`, is listed in the
repository marketplace as `evermatter-self-hosted`. It carries the same hooks and
skills as the hooked edition and bundles no MCP server. Install it on an
account that already connects Evermatter, for example a self-hosted server
added as a connector. Its hooks then activate that existing connection. The
hooked edition would add a second server that points at Evermatter Cloud.

The server edition, `claude-server`, is a template that ships inside the Python
package at `src/evermatter/_plugins/claude-server.zip`, outside the marketplace. It
carries the hooked edition's hook registrations and a server at the reserved origin
`https://server.invalid`. A self-hosted server with `EVERMATTER_BASE_URL` serves it at
`/claude-plugin.zip`, with its own origin in place of the placeholder and a plugin
name derived from its host, so its user installs everything in one upload.
The server adds the skills and fills in the hook scripts from its own install. The
template holds no skill and an empty file for each script, so two branches that edit
one of them do not conflict on the archive. Its manifest keeps the release placeholder,
which the server fills in too, so a release cut leaves the template unchanged.
`scripts/cloud-plugin.py check` compares the packaged template with a fresh build.

The Gemini CLI extension is the `gemini` edition: `gemini-extension.json` and every Cloud
skill, built from `definition.json` (the server address) and the scaffold, with the release
filled in. Gemini CLI installs from the GitHub release asset whose name starts with its platform
(`linux.`, `darwin.` or `win32.`), and downloads the whole source tarball when none does. So
`release_assets` and `release_asset_aliases` upload the one `gemini.zip` as
`linux.evermatter.zip`, `darwin.evermatter.zip` and `win32.evermatter.zip`; no other release
asset may start with a platform name. The repository root keeps only `gemini-extension.json`,
which Gemini CLI's gallery crawler reads, as a byte copy of the archive's manifest that
release-please bumps like `server.json`. The root must hold none of the folders that Gemini CLI
loads from an extension root (`GEMINI.md`, `commands`, `agents`, `policies`, `hooks`, `skills`,
`themes`). `check` rejects a root manifest that differs from the build. The gallery lists a
public repository through the `gemini-cli-extension` repository topic, which a maintainer sets
in the repository's About section; the build cannot set it. Users run
`gemini extensions install https://github.com/substrate-systems/evermatter`. Gemini CLI then
installs the latest release and finds later ones; a `--ref` would freeze the install on that tag.
Releases cut before this edition carry no platform archive, so their install is the tarball with
the server only.

The Codex edition, `generated/codex-hooks`, is named `evermatter`. It carries the Cloud MCP server,
the skills and `hooks/hooks.json` with the retrieval, tool-result, capture and continuation hooks. The
hooks run the canonical scripts with `--client codex --activation-mode mcp`, keep state in
`PLUGIN_DATA`, and carry a `commandWindows` line that calls `py -3`. OpenAI's directory refuses
lifecycle hooks, so the `openai` edition stays without them.
The README and the assistant guide name this edition only after its real-client proof has passed; until
then its setup steps live here and in its own readme.
Codex installs from the repository, not from a release asset. `.agents/plugins/marketplace.json`
at the repository root lists the edition with `source: local` and
`path: ./plugins/cloud/generated/codex-hooks`. `check` compares that file with the build. A person
pins the install to a release. The sparse paths limit what Codex checks out, not the history that it fetches:

```bash
codex plugin marketplace add substrate-systems/evermatter --ref v<version> --sparse .agents/plugins --sparse plugins/cloud/generated/codex-hooks
codex plugin add evermatter@evermatter
```

Codex asks for trust in `/hooks` after every install and update, because all five hooks return as
untrusted. To update, the person runs `codex plugin marketplace remove evermatter`, repeats the
`marketplace add` command with the new tag in `--ref` and runs `codex plugin add evermatter@evermatter`
again, then trusts the hooks. Before the first install, the person
removes an existing Evermatter MCP entry, directory plugin or `install-hook --client codex`
registration, so Codex holds one connection and runs each hook once. `install-hook --client codex`
also skips its own hooks while this plugin is enabled in Codex's `config.toml`.

The Antigravity edition, `generated/antigravity`, is named `evermatter`. The CLI installs it from the repository:

```bash
agy plugin install https://github.com/substrate-systems/evermatter/tree/v<version>/plugins/cloud/generated/antigravity
```

This needs `git`. The same line with a newer release is the update: the client replaces the plugin and keeps
the sign-in, the settings and the hook state. Without `git`, and for the App, the `evermatter-antigravity.zip`
release asset holds the same folder, for `agy plugin install <folder>` or a copy into `~/.gemini/config/plugins/`.

The folder holds `plugin.json`, `mcp_config.json` with the Cloud server and every published tool marked `eager`,
the skills, `rules/AGENTS.md` and `hooks.json`. The rule is the level-neutral activation text that
`MCP_ACTIVATION_RULE` holds in the retrieve hook script; the build copies it, so the text
lives once. `hooks.json` registers three hooks, all from `scripts/` with `--client antigravity`:

- `PreInvocation` runs before each model call. It adds the saved level, a reminder that waited for the next
  message and the notice about an old plugin, each only when it is new in the conversation.
- `PostToolUse`, for `mcp_evermatter_.*` and `call_mcp_tool`, learns the level, the saves that landed and the
  server's release.
- `Stop` runs the capture check, which reads the client's own log of the conversation.

They keep state in `~/.gemini/evermatter-hooks`, in a folder for each connection, and key it on `rootConversationId`, so a subagent's tool results
count toward the root conversation. The message and Stop hooks act only where `conversationId` equals
`rootConversationId`. The Stop hook acts only when `terminationReason` is `NO_TOOL_CALL` and no continuation is
active. A command that still runs does not silence it. Antigravity CLI 1.5.22 and App 2.38 are the first releases
that send the root key. Older clients get the rule as `~/.gemini/config/rules/evermatter.md` with
`trigger: always_on` in its front matter, without the plugin.

After the client shortened a conversation, no hook runs before the next model call. The hooks add their text again
before the one after it. The assistant guide says what this means for a person.

The client's log is not a documented interface. `tests/test_antigravity_client.py` therefore runs the real `agy`
against a stand-in for the model and the server, with no outside network, and is skipped where `agy` or `unshare` is
missing. Run it before a release that changes these hooks, and name the client version in the pull request. The
hooks were tested on Antigravity CLI 1.6.3 and not yet in the App.

The self-hosted edition, `antigravity-server`, is a template in the Python package at
`src/evermatter/_plugins/antigravity-server.zip`. `evermatter install-hook --client antigravity` fills in the
connection, the skills and the installed release, and gives the folder to `agy plugin install`. Its hooks
also add the session context and the whole profile. It has the same plugin name, so it replaces the Cloud edition and
is replaced by it. The template holds no key, and the command refuses a connection that needs one.

Below `maximal`, the Grok Build hooks ask for nothing. A lower level asks only after a
commit, a push or a file handed over, and that client documents no transcript rows that would show one.
Saving then rests on the skill and the server's instructions.

Every hook of an edition that holds the Cloud address, and of the connector edition, runs with
`--account-level`. Such a hook takes the level from the environment or from an Evermatter tool result of the
last day. A level that the server reports counts although the person never saved one. With neither source, the
hook serves the level-neutral activation text and asks for no save. It never falls back to this machine's
setting or to `balanced`, because a person who saved `off` must not be asked to save after a day without
Evermatter. In a conversation longer than a day, the hooks can stay neutral until the assistant reads the
instructions again.

The prompt, Stop and tool-result hooks keep the level, the save marks and the reminder timing in one state
folder inside the plugin's data folder. On Linux and macOS they check the write access to that folder and to
each folder above it, and refuse these cases:

- Write access for everyone, or for a group. A folder above that has the sticky bit is accepted when root or
  the person owns it, as with `/tmp`.
- A state folder that another account owns.

On Linux, group write is accepted for the person's private group: the person owns the folder, the folder has no
access list, and its group is the person's primary group, bears the person's account name and has no other
member. A umask of 0002, the default of Debian and Ubuntu, sets such group write on the folders that a client
creates. A group with another name is refused, also when the person is its only member.

The check reads permissions. It accepts a folder above that another account owns when its mode gives no write
access to a group or to everyone. The compaction checkpoint hook does not use this check: it checks only that
its own state folder has mode 0700.

When the folder is refused, the hook stores no level, so it stays neutral, and nothing tells the person. The
remedy is `chmod g-w,o-w <folder>` on each such folder on the path to the plugin's data folder
(`plugins/data/<plugin>` in the Claude Code configuration folder). For another owner or an access list, correct
that instead.

A symbolic link on that path is refused as well, and so is a data folder that is itself a link, because a link
could take the state to a folder that the hooks did not check. `chmod` does not help there: every part of the
path must be a real folder. Claude Code gives its hooks the path below its configuration folder without
resolving links. When that folder is a link, or sits below one, either replace the link with the real folder or
start Claude Code with `CLAUDE_CONFIG_DIR` set to the resolved path. With that variable, Claude Code keeps its
`.claude.json` in the configuration folder and does not use the one in the home folder, so what that file holds,
such as the person's own MCP servers, does not carry over. When a link is below the configuration folder,
replace it with a real folder.

This is a change for `claude-hooks` and `claude-connector-hooks`. With no level seen yet, or one older than a
day, their hooks acted at this machine's setting, else at `balanced`, and could ask for a save after a commit or
a push. Where the hooks refuse the data folder, that fallback was all they had, so those installs get no save ask
until the folder is corrected or `EVERMATTER_PROMINENCE` sets a level.

The Grok Build edition, `generated/grok`, uses the Claude plugin layout:
`.claude-plugin/plugin.json`, `.mcp.json`, the skills and `hooks/hooks.json`. Its hooks run with
`--client grok`, keep state in `GROK_PLUGIN_DATA`, and match tools as `evermatter__.*`. The Stop
hook acts only when `reason` is `end_turn` and `stopHookActive` is false. A `UserPromptSubmit` hook
notes that a person typed the turn: Grok Build gives a prompt of its own a `promptId` that is not a bare
UUID, and a subagent's a `subagentType`. That hook prints nothing, because Grok Build drops its text. No
hook can add context before a turn, so recall rests on the skills and the server's instructions. A person
installs the edition pinned to a release with
`grok plugin install substrate-systems/evermatter@v<version>#plugins/cloud/generated/grok --trust`.
The repository holds no Grok marketplace file, because an install from one is not pinned. Grok Build also
reads `.claude-plugin/marketplace.json`, so a person who adds this repository as a Grok marketplace sees the
Claude plugins, not this edition. The hook payloads follow Grok Build's public source
(`xai-org/grok-build`) and payloads recorded from version 1.0.116.

The hooked and connector editions name themselves in `plugins/cloud/definition.json`
under `edition_identities`. The hooked edition shows as "Evermatter" and the
connector edition as "Evermatter (self-hosted)". Each description opens with the
account it serves, so a person can choose from the listing alone. Claude
manifests carry the short `claude_summary` after that lead; the readme keeps the
full description. The build refuses a Claude manifest whose description exceeds
500 characters, which claude.ai's plugin upload rejects, or whose name breaks the
directory's lowercase-hyphen rule.

Hook installation health does not prove that the client loaded or executed the
registration. Native acceptance must observe a normally trusted fresh session,
its compiler call, and governed capture/readback. Explicit MCP mode instructs
the agent to check live capabilities before capture; a legacy local restart marker is not
MCP availability evidence. Nested Codex code-mode JavaScript or printed output
does not establish successful writes or available tools for reserved owner gates.

The public OpenAI ZIP deliberately has no lifecycle hooks or app references:
[current submission rules](https://developers.openai.com/plugins/deploy/submission)
reject both. This is separate from the `codex-hooks` edition, local Codex hook support and the release's
`install-hook` profile provisioning. Workflow Skills already provide the
user-invocable workflows; additional command/agent copies are not required.

The two OpenAI editions, `openai` and `codex-hooks`, are written for the tool list that OpenAI's apps get on
Evermatter Cloud ([the list and what it leaves out](openai-tool-list.md)). `src/evermatter/openai_edition.py` rewrites
the shared skills and the capture and recall hooks for it, and leaves out the `evermatter-curate` skill, because the
list has no curation operation. The build then refuses a skill or a hook that names a general tool, an operation, an
unlisted tool, or a field or value that the tool does not take. The shared skill files stay the one source: change
them first, and correct the passage in `openai_edition.py` when the build names it.

The package version comes from the checked-out `pyproject.toml`, not an installed
Python distribution. Regenerate when the release version, canonical skill,
definition or `plugins/cloud/evals/cases.json` changes. Release Please regenerates
the Cloud packages on its release branch. GitHub release assets carry
the names that `release_assets` in `plugins/cloud/definition.json` sets:
`evermatter-claude.zip`, `evermatter-claude-hooks.zip`, `evermatter-openai.zip`,
`evermatter-antigravity.zip`, the Gemini CLI platform archives and `evermatter-release.json`. `release_asset_aliases` also uploads an archive under
another name: a former name while a published download link still uses it (remove that alias once
the link moves), and the other platform names of the Gemini CLI archive. Verify their digests against the tagged source before
uploading them to a directory.

## Native acceptance

Use a dedicated sample account/vault. Never put original conversations, OAuth
tokens, reviewer credentials or customer memory in Git or a plugin ZIP. Store
captures in an operator-owned directory outside public build inputs.

Install the generated package, connect through OAuth and run the same
`plugins/cloud/evals/cases.json` journeys in Claude Chat, Cowork, Code, ChatGPT
and Codex. Retain each surface's actual clean-install/authentication observation
and a bootstrap tool result. Confirm the deployed image/version is current and
the protected resource matches the package. Bootstrap must report current
`server.version`, `active_capabilities.profile`, available tools and live
engagement/envelope; the canonical digest is sent on the session request. A
successful session profile proves that request's digest matched. The stale-skill
case uses a disposable fault-injected install, records compact fallback, then
restores the original package. Never patch the canonical source for that test.

Run ordinary conversation, not “call tool X” prompts. In particular, proactive
capture uses the stated outcome without asking to save. Writes need an actual
successful tool result and a bound readback from a different conversation. Fresh
recall prompts must not supply the hidden synthetic answer. Test the recall case
with the plugin disabled as well, and read a Claude-written result from OpenAI
and an OpenAI-written result from Claude. Each journey needs a separate native
conversation identity. Trace observations cover the journey from bootstrap to
the final answer; cached bootstrap is not invented as another tool call.

Normalize observations without changing arguments, results or user turns:

```json
{
  "case_id": "grounded-recall",
  "kind": "native",
  "surface": "codex",
  "conversation_id": "native-session-id",
  "observed_at": "2026-09-30T12:00:00Z",
  "identity": {"version": "source-release", "skills_digest": "digest", "corpus_digest": "digest", "profile": "product-cloud", "resource": "https://mcp.evermatter.ai/mcp"},
  "package_sha256": "installed-archive-digest",
  "marker": "unique-synthetic-marker",
  "plugin_enabled": true,
  "observations": [
    {"kind": "user", "text": "What retrieval approach did the sample project choose?"},
    {"kind": "tool", "name": "read_instructions", "arguments": {}, "result": {}},
    {"kind": "assistant", "text": "actual answer"}
  ]
}
```

This structural example intentionally cannot pass: replace placeholders with
observed facts, include actual activation/grounding, and retain native sources.
Tool names in the common projection omit provider namespace prefixes; preserve
the original names in the native export. Installation observations use
`kind: "installation"`, actual `package_sha256`, `resource`,
`oauth_flow: "authorization_code_pkce"` and `result: "connected"` after observing
successful native authentication.

For a capture, include `readback` with its own `conversation_id`, `surface`,
`identity`, timestamp, prompt and observations, including a `read_page` call
whose result is the page that the write returned. Its result and answer must contain
the unique content marker. Give that readback its own native evidence too.
Its observed user turn must exactly match the separate `prompt` field, without
supplying the marker or answer. Grounding binds each citation to the page/hit
containing the marker. An `add_observation` call with `preview: true` is not a capture: acceptance
requires a saved write (`mutated: true` or a `user_summary`). Proactive capture requires the live
`engagement.envelope.classes.proactive_capture.disposition` to be `silent`.

Each native record has an `evidence` object:

```json
{
  "native_export": {"path": "exports/original.jsonl", "sha256": "original-digest"},
  "projection": {"path": "projections/journey.json", "sha256": "projection-digest"},
  "native_locator": "codex://session/native-session-id",
  "inspection": {"method": "native-export-inspection", "reviewer": "operator-label", "reviewed_at": "2026-09-30T12:05:00Z", "native_sha256": "original-digest", "projection_sha256": "projection-digest"}
}
```

The projection file is the exact native record minus `evidence`. Retain the
original UTF-8 JSON/JSONL/text export, including conversation identity, user turns
and tool trace. An independent inspector compares the projection with the actual
native export/UI and records that inspection; do not relabel a unit fixture.
Native locators are Claude conversation URLs, ChatGPT conversation URLs, or
`claude-code://session/`, `claude-cowork://session/`, `codex://session/` identifiers.
The checker verifies integrity/completeness, not cryptographic platform origin.
It cannot replace this inspection or recover observations omitted by a client.
Evidence expires after seven days and after any package/runtime/corpus change.

The private `manifest.json` has `schema_version: 1`, `surfaces` (one object per
surface with `surface`, `installation`, `cases`, `disabled_comparison`) and
`cross_readbacks`. Each cross readback names `write_surface`, `write_case`,
`read_surface` and its independently captured `readback`. Disabled comparisons
use the grounded-recall prompt in a fresh chat, `plugin_enabled: false`, and
cannot contain Evermatter calls or the hidden marker. Missing records fail closed.

```bash
uv run --frozen python scripts/cloud-plugin.py evaluate --trace <private-trace.json>
uv run --frozen python scripts/cloud-plugin.py readiness --evidence <private-evidence-directory>
```

## Directory preparation and submission

### Public metadata and branding

`plugins/cloud/definition.json` owns the public copy, starter prompts and provider release notes.
The producer maps `short_description` to OpenAI's subtitle and `description` to OpenAI's long description and to each edition's README.
A Claude manifest's `description` is the edition's `lead`, where it has one, followed by `claude_summary`, because Claude listings take a shorter description.
Connector preparation exports `claude_tagline` for the portal where that field is available.
The Claude plugin manifest has no invented tagline field.

`plugins/cloud/assets/` holds the approved Dot E icons and their size variants.
OpenAI uses the full PNG for its listing and the compact PNG in the composer.
Claude uses the full PNG: its directory accepts a square PNG or JPEG from 512 to 2048 pixels, under 2 MB, and does not accept SVG.
Claude takes the package icon as the listing icon only when the plugin is first saved or submitted in its developer portal.
A later package icon does not change an existing listing's icon.
Provider previews remain the final check for provider-specific rasterisation.

### Claude credential-flow findings

These findings apply to the hooked edition; the directory edition has no hooks.
The registered Cloud hooks use the admitted MCP connection.
The retrieve and capture registrations fix `--activation-mode mcp` before ambient transport settings are read.
The retrieve hook emits native activation guidance without selecting its REST or CLI transport ladder.
The capture hook's episode door returns before it builds any REST request in MCP mode.
The continuation hook reads local structural state and uses a restricted environment for its fixed Git probes.

The Cloud-shipped scripts no longer contain the self-hosted credential transport.
`evermatter_local_credentials.py` owns every read of a local credential and every authenticated REST request.
It also opens the connection: a hook calls `Lane.post` and imports no network module.
The producer excludes that module from the archive. The Cloud hook scripts therefore read no credential, import no network module and open no connection themselves.
The retrieve and capture hooks load it through the continuation script's optional sibling loader.
Where the module is absent, those hooks behave as when no credential is configured.
Do not prune Python functions during packaging or create a second Cloud hook implementation to change a scanner result.
The split lives in the canonical source, so self-hosted installs run the same code.
The registered-hook regression check scans the shipped scripts for our closed set of credential identifiers and for imports of a standard-library network module.
It then executes all five events with conflicting transport settings and synthetic credentials.
It records attempted credential-file reads, network connections and unexpected child processes even when a hook soft-fails.

An automated credential-flow finding requires review of those reachable paths; its text alone does not prove credential forwarding.
Keep the finding and the execution evidence available to the directory reviewer.
`USES_HOOKS` describes an intentional supported component.
Directory-only manifest fields are supported metadata, not a reason to remove policy links or the icon.
Older Claude validators can report those fields as warnings; record the validator version and its actual result.
`claude plugin validate --profile directory` on Claude Code 2.1.316 reports no unrecognized-field warning for `documentationUrl`, `privacyPolicyUrl`, `supportUrl`, `termsOfServiceUrl` and `icon`, so they stay.
The directory's automated review of the `claude` edition reported an unknown `plugin.json` field and an icon in two places. The three editions that carry a Claude manifest now hold the icon only at `.claude-plugin/icon.png`, with no `assets/` folder, and the directory edition's manifest holds the two names, a one-line description, the author, the links and the version. Its fields are all documented ones. The readme holds the long description and `.mcp.json` the server address. The reviewer's text names no field, so check the next review's warning against this manifest.

### Updating an existing listing

Keep the current human-review submission unchanged until the operator approves the proposed update.
Keep the proposal on its feature branch and confirm the directory's tracked branch before integration.
Do not overwrite an existing release asset or change the plugin name, publisher, MCP resource or OAuth flow in an update.
A change of plugin name or MCP resource is a new listing: see "Moving a listing to a new name or address".
Proposed artefacts must name their source revision, package version and SHA-256 separately from an official release.

After operator approval, use the existing OpenAI plugin:

1. Select **Create draft from ZIP** and upload the approved archive; the existing plugin gains a new draft.
2. Inspect **Metadata & Skills** and **MCPs**; the copy, icons, policy links and existing OAuth connection match the proposal.
3. Review the draft's checks; any remaining findings have their actual evidence attached for manual review.
4. Select the approved submission or publication action; the portal records the selected version and its actual state.

Every edition's readme carries two generated sections that a directory reviewer reads. "What the
tools do" has one line per Cloud tool that is not read-only: the first sentence of the description that the
server sends for it, then what its hints allow, built in `src/evermatter/cloud_plugin_tools.py`. `tool_lines`
in `definition.json` replaces a first sentence that instructs the assistant, and `tool_notes` adds what the
hints do not say. Then "Recordings and voices" is the paragraph that
`definition.json` holds under `recordings`. Paste both from the `claude` edition's readme into the
Claude connector listing and the OpenAI portal's description, and never write them by hand. The
build refuses a `tool_lines` or `tool_notes` entry that names a tool the server no longer lists. The OpenAI
manifest's long description carries the recordings paragraph too; no Claude manifest carries either text.

After operator approval, use the existing Claude listing:

1. Confirm the tracked repository, branch and plugin folder `plugins/cloud/generated/claude`; the existing submission remains identified.
2. Release the reviewed change through that tracked branch; the portal observes the intended new version.
3. Inspect its validation, security findings and icon previews; the package contains no hooks, no script and no package install.
4. If the listing still shows an older icon, change the listing icon in the portal where it allows that; the package icon cannot change it.
5. Update the connector tagline where supported; the connector keeps its existing MCP resource and OAuth configuration.
6. Select the approved review or publication action; the portal records the actual outcome without an automatic withdrawal.

### Notes for OpenAI's reviewer

Put these facts in the submission's notes to the reviewer. They say why the reviewed tools can differ from what another
app shows at the same address:

- On Evermatter Cloud, OpenAI's apps get a tool list of their own. The submitted plugin's skills are written for it.
- Every other app gets a list that has two general tools in addition, `inspect_memory` and `manage_memory`. They carry
  operations that the list for OpenAI's apps leaves out. A call of them from one of OpenAI's apps runs nothing.
- The server tells the apps apart by the client id of the sign-in, or by the client name that the sign-in service gives
  it. It does not read what an app says about itself in the request.
- The older public listing connects to another address. It keeps the full list, with the two general tools, until that
  listing is withdrawn.

### Moving a listing to a new name or address

Neither portal renames a package, and the Claude connector keeps the MCP resource it was reviewed with.
A release that changes the plugin name or the MCP resource therefore moves each listing:

1. Release the renamed packages; the release assets carry the new name.
2. In the OpenAI portal, create a new plugin from the new OpenAI ZIP; keep the old plugin published.
3. When the portal asks to verify the MCP host's domain, set `cloudGateway.openaiAppsChallenge` to its token in the private platform values and upgrade the platform release.
4. Confirm that `https://<MCP host>/.well-known/openai-apps-challenge` returns exactly the token, then select "Verify Domain" and submit the plugin.
5. In the Claude directory, submit the plugin folder `plugins/cloud/generated/claude` again and a connector with the new MCP resource.
6. After each new listing is approved, unpublish or withdraw the old one; users of the old listing move once and sign in again.

Expected result: each portal lists one approved plugin under the new name.

Prepare five positive and three negative review cases from the shared corpus.
The OpenAI ZIP already includes those cases. Keep the same publisher and Cloud
resource on Claude's connector and plugin bundle entries. Validate the bundle
with the native provider validator; repository schema checks are not its result.

Use all platform-supported countries without an extra product allowlist.
OpenAI's `publication.countries: []` removes country restrictions. Launch as an
existing-account connection, with `review.commerce: false`: no subscription sale,
checkout links or upgrade promotion through the plugin. Website billing remains
separate. These are current [OpenAI targeting/submission rules](https://developers.openai.com/plugins/deploy/submission)
and [digital-subscription commerce rules](https://developers.openai.com/plugins/plugin-guidelines).

Private preparation metadata supplies `publisher_name`,
`publisher_verification_reference`, `countries: []`, `commerce: false`,
`demo_recording_url`, `demo_access_check_reference`,
`reviewer_access_portal_reference`, and `verified_policy_urls` matching the four
URLs in the definition. Verify page contents, not merely HTTP success. Record a
real accessible demo and enter dedicated sample reviewer access in the secure
portal. Do not put credentials or reviewer instructions in package metadata.

```bash
uv run --frozen python scripts/cloud-plugin.py materials --metadata <private-metadata.json> --evidence <private-evidence-directory>
```

This prepares fields and enforces readiness; it does not submit or accept legal
terms. Submit Claude's connector and bundle through the same publisher, and the
one OpenAI package to its universal ChatGPT/Codex directory. Retain actual portal
submission IDs/states and reviewed archive digests separately from approval and
publication. An uploaded draft, passing local tests or generated materials are
not a submitted listing. The operator accepts applicable legal attestations.

Platform contract sources audited 2026-09-30:
[Claude platform support](https://claude.com/docs/plugins/platform-support),
[Claude directory publishing](https://claude.com/docs/directory/publish),
[OpenAI portable packaging](https://developers.openai.com/plugins/build/plugins),
[OpenAI submission](https://developers.openai.com/plugins/deploy/submission).

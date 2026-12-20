## Context

`ProjectBindings.working_subjects` (src/evermatter/project_keys.py) resolves one `repository` and one `workspace` to projects, the key match before the folder listing. `domain_profiles.read` adds those projects' domains after the turn's own, within `profile_subject_domains_max` (default 2, 0..8), and today drops domains past that cap without listing them (domain_profiles.py ~196). The hook's `attribution()` sends the in-process key of the working folder's `origin` remote. The plugin registers the hook on prompt and session events; `install_hook` registers it on PreToolUse and PostToolUse only when the person selects native checkpoint bindings. The hook already reads a bounded conversation tail (`CONVERSATION_TAIL_BYTES`, 64 KiB, 50 ms budget) with Claude and Codex parsers.

Coding agents mostly work through shell commands, which change directory with `cd` or address another repository with `git -C`; tool inputs that carry a path key are a small share of their calls. A Claude transcript record carries the session's current working directory, which follows a `cd` that Claude Code keeps. Codex `exec` inputs are code, not JSON.

Goals held in memory have to reach the work before any check can hold the work to them.

## Goals / Non-Goals

Goals: one recall serves the profiles of each repository the work touches; the hook finds them from where the session actually worked; a newly touched repository's goals arrive within the same turn on hosts where the hook runs after tool calls.

Non-goals: capturing goals stated in chat (change `capture-goals-stated-in-chat`); requiring goal lines at merge (merge and review tooling, which can already pass a pull request's repository to `recall_context`); seeing `git -C` targets, which only command text shows.

## Decisions

### D1. A separate `repositories` field

`repositories` accepts a list of at most 4 strings of at most 512 characters, each a remote URL or a key; `repository` stays as it is. Any other value is rejected with an error that names the limit. An older service rejects the unknown field with its unknown-parameter error. No existing fallback rung drops it (the REST ladder drops `repository`, `native_skills` and `workspace`; the native session fetch drops `repository` and `workspace` together), so this change adds one rung first on every path that sends it: on a refusal (any HTTP 400, which is how the REST lane reports an unknown parameter without its body; any non-zero CLI exit), retry once without `repositories` and keep everything else, the conversation included. The hook sends `repositories` only when it names a key beyond `repository`, so a one-repository session sends the same request as before and an older service sees no refused request. The working folder's profile then keeps arriving during version skew. A list-typed `repository` was rejected: older services turn it into text and silently match nothing.

### D2. Order and visible cuts

Working subjects are, each once: the projects of `repositories` in list order (most recently touched first), then the projects of `repository`, then the `workspace` key match, then the `workspace` folder listing, as today. Their domains fit after the turn's domains within the unchanged cap. A subject domain that the cap or the budget cuts is listed in `omitted` with its label and ref, never dropped silently; this changes single-repository responses too, and `state` may read `ready` with only omissions. Working-folder-first ordering was rejected: a working-folder project with two profiled domains would take both default slots from the repository the work is in.

### D3. Touched repositories come from working directories

The existing conversation-tail reader also collects working directories, most recent first: the `cwd` of each Claude transcript record, the `cwd` of Codex `turn_context` records, and the `cwd` of the hook payload. The native session-only fetch path does not call the tail reader today and gains that call. Each directory resolves to a key with the existing in-process `repository_key_for`, cached per directory within one hook run; at most 4 distinct keys are kept. These are fields of each client's own transcript record format, read by the parser for that client; no command text is parsed. A directory without an `origin` remote resolves to nothing; a tail that cannot be read leaves the working folder's key alone.

Stated limits, where the hook does not see the repository and only the agent's own recall can name it:

- `git -C` and absolute paths, which only command text shows.
- A `cd` that Claude Code undoes. It keeps a directory change only when the command succeeds and ends inside the project or an additional working directory.
- A `cd` inside a lane, which Claude Code never carries over. A lane starts where the session is, so the session's own records already name that directory; reading lane transcripts as well was dropped because it finds nothing more.
- Codex, whose `turn_context` `cwd` rarely changes within a session (to be measured on Codex in task 4.2; not yet run).

### D4. Mid-turn delivery on Claude Code in MCP mode

The installer adds one `PostToolUse` entry for Claude Code in MCP mode. Its `if` filter is `Bash(cd *)`, which Claude Code checks against each subcommand, so a command without a `cd` normally starts no process. Claude Code runs the hook unfiltered for input that it cannot split; that costs one process and no fetch. A test on Claude Code 2.1.352 confirmed the filter, that the hook's input already names the directory the `cd` ended in, and that the added context reaches the model in the same turn. The entry has its own flag and job, apart from the opt-in checkpoint entries on the same event, so a default installation gets it.

When the directory after the call resolves to a different repository key than the directory where the same call began (the transcript record that names the call, else the last directory read), the hook makes one fetch through the existing session path, with the session's touched repositories (the new key first) and its continuity token. It adds everything that path renders to the tool result's context: a changed map, stance or skills block in the same reply is shown too. The returned token is saved as that path already saves it, once what it marks held has been shown. The token records which profile generations the session holds, and the service marks a held profile `unchanged`, so a return to a repository adds nothing and the hook keeps no record of its own. After compaction the token follows its existing rule, so goals reach the compacted session again. No key, remote or path is shown to the model.

A lane's tool call makes no fetch: the token belongs to the session, so goals shown to a lane would be marked as held and the main agent would never see them.

Stated limits: D3's limits hold here too. Codex, whose hooks have no such filter, and installations without this entry get a directory that the transcript records at the next prompt.

Rejected: Claude Code's `CwdChanged` event, which fires on exactly this change but cannot add context.

### D5. Tool-only clients

The `recall_context` description says to pass the repositories the task touches, as remote URLs. The server instructions do not change: they are at their 900-character bound, so a new sentence would displace a rule that they must carry. The description is text; its reach on tool-only clients is measured (task 4.3), not assumed.

## Risks / Trade-offs

- More profiles cost characters; the cap and `profiles_max_chars` bound them, and cuts are visible. Measure served bytes before and after (task 4.1).
- Each Bash call with a `cd` starts the hook, which reads the transcript tail (within the 50 ms reader budget) to detect a switch. The mid-turn fetch is a full empty-turn session fetch on a synchronous hook, once per repository switch; measure its wall time per switch and the number of switches per session (task 4.1).
- Listing cut subject domains changes existing responses; scenarios pin the new shape.

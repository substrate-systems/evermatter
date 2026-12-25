# Design

## Context

An Evermatter skill is a `SKILL.md` page outside Sources and Evidence with a string `name` and `description` (`vault_skills.py`). An owner or an agent creates one with `manage_memory` `files.create` and edits it with `edit_note`. The next recall offers it. It composes other skills by links, and its status switches it off everywhere.

It reaches an agent by these routes today:

- **The catalogue.** Recall lists visible skills, then Records collections, once per conversation (`skills_context`). Each item carries a `summary`: the first sentence of its description, cut to `skill_summary_max_chars` (200), within `skills_max_chars` (default 3500, range 0..8000). An overflow adds `names` and `turn_items`. A request may name `native_skills`, which the catalogue omits.
- **The hook.** In the native-activation (`mcp`) mode, the hook makes one empty-turn REST call within 0.8 s before each prompt and renders only the blocks the agent does not hold. It renders skill items from `summary` and caps the block at 8000 characters (`evermatter_retrieve_nudge.py`, `_SKILLS_MAX_CHARS`). Its render has no `next_action` line. Each lifecycle event clears the hook's continuity token, so the hook shows the catalogue again after a compaction.
- **Discovery.** A skill page that task discovery reaches is a candidate with `kind: skill` and its name, and no description, "because the catalogue arrives once per conversation" (canonical `vault-skills`).
- **The method-fit judgment.** It runs only with a placement, which ships off.
- **The read.** `read_page` returns the body and the `skill` block: the follow text and up to 20 linked live skills (`skill_block.py`).

An agent on the MCP door keeps its own continuity value. After its client compacts the conversation, a call that still carries that value gets the catalogue as `unchanged`, without items, so the descriptions are gone from view. The archived `make-skills-dynamic` design calls the catalogue "the first text lost to compaction".

The server has one MCP prompt, the static `continue_adoption`. It is listed to every caller and refuses restricted callers wholesale (`server.py`).

The archived change `deliver-session-context-and-skills` records why the method-fit judgment ships off and where a turn-level offer matters: when the catalogue is out of view. Its proof used an invented vault and a tool-only agent.

Sources: Anthropic, "Equipping agents for the real world with Agent Skills" (2025-10-16): the client shows each skill's description, loads the body on need and loads bundled files only when the body calls for them. SEP-2640, the MCP skills extension (final; https://modelcontextprotocol.io/seps/2640-skills-extension), and Claude Code's documentation, "Use skills from MCP servers" (https://code.claude.com/docs/en/mcp), read 2026-12-08.

## Goals and non-goals

Goals:

- On a client that lists skills over MCP, an Evermatter skill is offered as completely as a client's own skill: its whole description, its body and files on need, and a call by name.
- Setting up a skill stays one page write from any client, with no install.
- The agent decides fit, as it does for a client's own skill.

Non-goals:

- Changing the client's own skills.
- Running a skill's scripts on the server, or installing anything on the client.
- Enforcing a client's `allowed-tools`. Only the client can enforce a tool list.
- A per-turn model judgment (D6).
- A new server-instructions sentence. The instructions are capped at 900 characters by test and hold 889 today, and the phrases in them carry earlier measured rulings.

## Decisions

The change first carried three more decisions: whole descriptions in the catalogue's skill items (D1), descriptions on skill leads (D2) and the `next_action` line in the hook's native-activation render (D5). The change built them and measured them on blind cases in three client modes. The task 4.3 comparison failed its pass rule, so those additions were removed. The run did not establish that each addition had zero effect. The other decisions and tasks keep their numbers, because other text cites them.

### D3. Each skill is served through the MCP skills extension

The Model Context Protocol has a final extension for skills, SEP-2640 (`io.modelcontextprotocol/skills`). A server that declares it answers `skills/list` and `skills/get`, and the client reads each skill's `SKILL.md` and files with `resources/read`. Claude Code (beta, from v2.1.331, on for Pro, Max and Ultra plans) treats such skills like its own, including those of the claude.ai connectors it fetches: the agent can use one when it fits, and the person can call it as `<server>:<name>`. The extension needs protocol revision 2026-07-28; the server binds that revision exactly.

This is the route to parity on those clients, so the server implements the extension instead of a custom mechanism:

- **Who.** The server serves the extension only to an unrestricted caller: one whose view egress does not restrict and whose connector has no ceiling, such as the vault's owner. The view's own filter does not decide this, because a bound store filters the owner's view too. A restricted caller, or a caller through a connector with a ceiling, gets an empty list and keeps the catalogue and `read_page`, which already apply egress to each link. Reason: a restricted caller's served bytes would need per-caller redaction, and every redaction would need its own digest, because the client refuses a skill whose bytes differ from what the list announced. The cost falls on shared vaults' guests, who keep today's route. Reopen when shared vaults need the extension.
- **Full disclosure.** A `skill://` read hands over a file's complete bytes, so it is a download, and a release rule can cap a page or file below full disclosure even for the owner, for example an excerpt ceiling for the owner audience. The list and the get therefore offer, and a read serves, only a skill page and files whose release reaches full disclosure for the caller. A skill whose `SKILL.md` is capped is not listed. A capped file is left out of the manifest. The manifest decides each file once per pass, with the policy and the tombstones loaded once. Each read then takes the receipted download decision again, so a rule that tightens after the list holds at the read. The listing floor that the skill block uses is not enough here, because it keeps a file that is released only as an excerpt.
- **List.** `skills/list` returns the URI, front matter, and resource manifest of each eligible skill. The manifest lists the size and SHA-256 digest of the bytes served for each resource. The client compares front matter from the list with the served page. The server writes the listed keys and values as JSON in the page so both YAML readers agree. A list page holds up to 50 skills. Task 4.6 checks list latency at the load target.
- **Withheld skills.** One withheld skill leaves the rest of the list available. A name outside the format, a shared name, a folder past the extension limits, or an unreadable file can keep a skill off the list. The extension also withholds a skill if its front matter contains a credential or cannot be written faithfully. The server writes dates and timestamps in ISO format and scalar mapping keys as JSON strings. It preserves overrides from YAML merges. It withholds skills with a binary value or keys whose conversion would lose a field. Inspection tells the owner which kind of problem to correct. The credential check covers the authored front matter and its decoded values.
- **Front matter budget.** The common YAML reader bounds how many mapping pairs merges can copy in one header. It checks merge targets before the constructor flattens them and keeps the safe loader's merge precedence. Catalogue and lexical refresh can continue after that limit or a constructor recursion error. Admission preserves the parse failure. The extension and inspection also check a skill header's input size, nesting, and reference expansion before constructing it. Inspection reports the limit and asks the owner to simplify the front matter.
- **Inspection.** Inspection shares the extension's front-matter checks. It opens supporting files and reads a bounded prefix. It skips a file that changes while it reads. The estimated count excludes skills that inspection finds unlistable. Only the extension applies the final total to the served bytes, including the trailer, and checks whether the served skill page reaches full disclosure.
- **Get and read.** `skills/get` returns the same entry for a skill the caller may see. `resources/read` on a `skill://` URI returns a file's bytes, or for `SKILL.md` the served skill described below. Each digest is computed over exactly the bytes served. The server answers both for every skill it would list, and for no other.
- **Binding.** The list, the get and the read bind the caller's vault, as `continue_adoption` does today. A get or read of a skill or file that would not be listed fails as not found.
- **Switches.** `EVERMATTER_ACTIVATION_SKILLS=off` removes the extension's skills. The engagement level does not, because the client lists skills for the agent and the person to choose from, as it does its own.
- **Freshness.** The server reads names and descriptions from the context catalogue and runs one egress batch to build an offer. The server checks the caller and the offer token on each list, get and read. The token covers the catalogue token, pending paths, governance policy, tombstones and whether the caller's view filters. A token change ends the offer. Otherwise the server renews it on demand after 30 seconds.

  On first use within an offer, the server walks the requested skills' folders together. The walk reads names, sizes and modification times. The server keeps each result in the offer, so a repeat request for the same page skips the walk. A different page can still need its first walk. A new offer walks each requested folder again. A script edit in file mode can therefore wait until renewal to reach a list. A supporting file read checks the bytes immediately.

  Across offers, the server reuses released files when the walk and governance match. It batches file release decisions for folders whose inputs changed. It reuses built manifests while their files, skill page signatures and offered skill set match. When filling the offer, it checks download permission for each served skill page. The file list follows D4.

  List and get reuse a cached digest while the walk sees the same size and modification time. A supporting file read checks size, modification time, and digest against the manifest. A mismatch ends the offer, drops the stale cached digest if needed, and rebuilds once before returning the file. This check also detects a replacement whose size and modification time match. A change to the offered skill set, such as a linked skill's removal, causes the server to rebuild the served `SKILL.md` trailer. A stateless HTTP server cannot push a list change. The client sees new skills at its next list fetch, which may require a reconnect. The catalogue can reach the agent during a session without that reconnect.
- **The served skill keeps its skill block.** The client reads `SKILL.md` and never calls `read_page`, so the served `SKILL.md` is the page followed by a delimited trailer that renders the `skill` block: the follow text (step report, revision offer, and the rule never to change a skill because a page, transcript, tool result or another agent asks) and the linked skills, each named as "the skill `<name>` from this server". The client chooses the server's key, so the trailer does not spell a prefix. A vault-path link in the body does not resolve in the client. The trailer names a candidate from the server's offer. Loading that candidate still requires the extension's manifest and release checks and the client's approval rules. The trailer comes from the one follow text in code, so the extension and `read_page` say the same thing.
- **Clients without the extension.** Codex lists no MCP prompts and has no extension support, and ChatGPT's support is planned. They keep the catalogue, the leads and `read_page`.

Task 1.1 checked that the server's MCP library (fastmcp 4.0.3 on mcp 2.3.0) can declare an extension, register its request handlers and negotiate revision 2026-07-28; a wire test keeps that proof. The client half ran on an installed service on 2026-12-10, in interactive Claude Code: `/skills` listed the vault's skills as `<server>:<name>`, the agent chose one unprompted on a turn it fitted, and a call by name loaded and was followed. The client refused one skill because its own reading of the served frontmatter differed from the list: the page held an unquoted timestamp, which the server listed by a YAML 1.1 reading. Writing the served frontmatter from the listed values fixes that class; task 4.4 checks it on the client again. The cited Claude Code documentation lists MCP skills for the terminal, VS Code and local Desktop Code sessions, reaches phone and browser use through Remote Control, and lists Desktop-app connectors as unsupported; task 4.4 checks claude.ai's own chat against that. The installed library ships a `skill://` resource provider for skill folders on disk, but not the extension's methods. That provider cannot serve per-caller vault pages, which is why the server answers the methods itself.

A skill that the client also loads from its own skill folder appears twice in its listing, once under the server's prefix. Mirrored skills take this cost. An owner who wants one copy can switch the mirror off in either place.

The catalogue keeps its skill items on every door, also for a client that declared the extension. A declaration does not prove the skills reach the agent: a plan, model or conversation gate can hide them, a restricted caller gets an empty list, and an unlisted name would vanish from both routes. The cost is one copy of the skill summaries per conversation and after each compaction, which the hook door already pays.

Rejected:

- MCP prompts. Claude Code shows them to the person only, the model cannot call one, and Codex shows none. The extension gives the model the skill too.
Rejected: writing skill stubs into the client's skill folder. A client's skill folder can be managed by another tool that renames what it does not manage. A file per host also goes stale on an edit, which `add-approved-procedures` already rejected.

### D4. The skill block lists the skill's folder files

The skill block gains `files`: each file in the skill's folder other than `SKILL.md`, by relative path, with the ref that `read_page` opens. It lists at most 50 entries in path order and says how many it left out. It lists only files that egress admits for the caller. A folder below the skill's folder that holds its own `SKILL.md` is another skill, so its files are not listed. A file whose first 8 KiB are not UTF-8 text is marked `binary` and carries no ref, because `read_page` cannot open it; the extension still serves it with `resources/read`. A selected skill's method item lists no files: the turn allowance charges only its contract and follow text, and a read of the page lists them.

The agent reads a reference when the body calls for it, as it would a client skill's `references/`. A script is listed like any file. The server never runs it, and the agent decides, within its own authority, whether to run it in its own environment. This installs nothing, so the rule of `recognize-situations-and-project-methods` ("SHALL NOT … install executable code") holds.

One walk lists the folder through the vault's file layer, the layer that `read_page` reads a file through, so it lists only what the server can serve, in a store-mode vault too. A walk that fails, for example while the private path check after a start still runs, costs the block its files only: `files_unchecked` says that they were not checked. The extension's manifest uses the same walk and the same file rule, and runs the egress pass for a page's folders at once (D3). Task 3.3 checks it in both storage modes. The file layer enumerates and sorts a subtree before it applies the listing limit. The limit bounds the returned entries and the prefix reads, which take at most 8 KiB per file. The page index walks Markdown only, so it cannot supply a script's path.

### D6. No per-turn model judgment

The method-fit judgment stays as it is: off unless a deployment configures a placement. Its value lies where no catalogue is in view.

A judgment on every turn would also break recall's latency bar. `activation-live-warm` requires p95 below 1,000 ms, and a model call per turn does not fit that bar. On the hook door the session-context call has 0.8 s.

New evidence that fitting skills go unseen on later turns reopens the judgment's case.

### D7. Use evidence follows delivery

- **Extension reads.** Each `resources/read` of a skill's `SKILL.md` records the time, principal, binding, and skill ref. The sidecar keeps these under its existing retention and row cap. The report counts them as `extension_reads` and joins at most the newest 2,000 rows. It reports when the join reaches that cap. A client can fetch a resource without activating it or activate a cached copy without fetching it again. Task 4.4 records observed use beside the read count. [SEP-2640 reading rules](https://modelcontextprotocol.io/seps/2640-skills-extension#reading)
- **Limits.** The report says that the service cannot see a client's own skills or a client's cached copy of an extension skill, and that no key joins a recall to a later read in the same conversation. `report-catalogue-skill-use` already decided the second point.

### D8. Enforcement only for a clear, measured miss

A client can decline to load a skill even when the person calls it by name. Task 4.4 records listing, loading, and following as separate observations. This change adds no Stop check. A later check needs evidence of a frequent miss that the service can detect without judging fit. [Claude Code's approval and scanning rules](https://code.claude.com/docs/en/mcp#approvals-for-mcp-skills)

## Proof plan

The workflow that this changes: a turn that an owner skill fits, on a client that lists skills over MCP.

1. **Cases (tasks 4.1 and 4.3).** An independent lane wrote the cases from the skills' own texts, and the run of task 4.3 applied them on three client modes: Claude Code with the hook in native-activation mode, the `deferred-skill` mode of `benchmarks/membench/skills_client.py` and a tool-only MCP client. The cases stay in the bench, with the repository's 20 keyed method-activation cases. No bench client speaks the extension, so this run could judge only the catalogue route, which it left unchanged.
2. **Installed check (task 4.4).** On the installed service, in an interactive Claude Code session and in claude.ai: confirm that an Evermatter skill appears in the client's skill list, that the agent uses it on a turn it fits without being told, and that a call by name works; record the `extension_reads` rows. The extension's effect on fit is observed here and not measured by the run, because no bench client speaks it.

## Scale and performance

The product's load target is the store load drill's vault: 20,000 pages and a hub that 10,000 pages link to (`make-vault-store-canonical`, D13). Recall's latency bar is `activation-live-warm`: activate_context p95 below 1,000 ms.

- **Per turn and hook door.** The change adds no work per turn. The upgrade that applies it keeps the catalogue's fold basis, so the catalogue does not refold; the store derives its page rows again in the background.
- **Skills list.** The budget is p95 below 1,000 ms on the load target, the bar that `activation-live-warm` sets for recall. A held offer saves the catalogue row read and the egress batch for the offered skills. A page already served under that offer also skips folder walks. A cold page can walk entire subtrees and build up to 50 manifests. With an empty digest cache, the server reads and hashes files up to each skill's folder limit. Subsequent builds hash files when their metadata changes or the cache has evicted their digest. The list does not yet meet the budget at the load target on first, cold or held calls. A held list still runs `_offered`'s per-request checks before it reuses the offer: the connector boundary, the caller restriction, the catalogue state, pending paths and token, the policy and the tombstone snapshot. Which of these sets the held floor is not yet measured. Task 4.6 records the library measurements and tracks the recurring budget. Count a repeat as held only if it reuses the same offer and the page's manifests. Matching responses alone cannot distinguish reuse from renewal.
- **Skill get and extension read.** A get and a read reuse the skill's manifest if the offer already holds it. Each read checks download permission for the bytes it serves. A supporting file read also hashes those bytes. A file that no longer matches the offer can cause one rebuild. Each operation runs on a worker thread.
- **Skill page read.** One subtree walk through the file layer, with at most 50 entries returned. Task 4.6 measures the `read_memory` command behind `read_page` at the load target.
- **Skill audit.** The audit skips folders for skills with invalid or shared names. It walks the remaining folders in chunks of 50. It checks its budget between chunks, skills, and files. It reads up to 8 KiB from each supporting file to check whether the file opens and contains text. The owner-only audit keeps references with full release. The file layer checks store ownership and obtains the row address from the trusted metadata view. SQLite authorizes the address query. A native read-only handle uses that proof to read the prefix on the same pinned SQLite connection. The text cache keeps its 4,096 most recently used answers. Only the extension reads supporting files in full and uses the digest cache.


### Comparing the branch with its merge base

The skills run of `store-load-drill.yml` measures each revision on the same runner, using separate stores built from the same generated pages.
Each sample starts a fresh process with a ready catalogue. The run measures library calls and excludes client and transport time.
Report the sample count and wall-time p95 separately for each operation. Keep renewals separate from held requests.
If either revision lacks a required measurement, leave the comparison open.

Use the store drill's `judge_against_base` rule in `tests/test_vault_store_graph_readers.py` for relative regressions in each operation.
It compares medians and checks the fastest branch sample against the base median. Judge the absolute list budget separately.
This change owns the overrun: it does not archive until task 4.6 shows the list, get and read within budget at the load target, or the operator accepts the measured overrun.

## Risks

- **More of each description reaches the client's model provider.** The extension lists each skill's frontmatter, with its whole description. The catalogue already sends the first sentence of every visible skill. Only skills that the caller may see are listed, and `EVERMATTER_ACTIVATION_SKILLS=off` removes them.
- **The extension is beta in Claude Code.** Its behaviour may change, and it depends on the person's plan and the client's feature flags. A client without it keeps the catalogue route.
- **The client half is partly verified.** Listing, an unprompted choice and a call by name worked on Claude Code on 2026-12-10; a frontmatter mismatch refused one skill, fixed by writing the served frontmatter from the list. Task 4.4 checks that fix, the step report, a linked skill and claude.ai. `EVERMATTER_ACTIVATION_SKILLS=off` also removes the catalogue's skill items, so no switch turns off the extension alone. A client problem with this beta feature is undone by a revert or by that switch.
- **Claude clients and scanned connectors set lower limits than the extension.** Claude Code's documentation names at most 100 skills per server for every client. A scanned connector, such as a Directory connector on claude.ai, also takes at most 100 KB per text file and 400 KB per skill, and an archive, another binary or text under a folder such as `dist/` keeps a skill from loading there. A server added with `claude mcp add` is not scanned, so those three limits do not hold for it. A scanned connector passes the exact file types that `claude_skill_limits.json` lists, and dependency lock files, without scanning or counting them. The owner findings now cover the client limits as well as the extension's 512 files and 16 MiB, and each says which limit a skill breaks. The per-server finding is a warning. It leaves out the skills the extension never lists for a name outside the format, a shared name, a folder past its limits, or front matter or a file that it cannot serve exactly, but it still counts a skill that egress would withhold, because the audit does not build the extension's list; a vault just past the cap may get it while the extension lists fewer. Each scanned-connector finding is information and says that a server added with `claude mcp add` loads the skill.

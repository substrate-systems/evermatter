# Design

## Context

An Evermatter skill is a `SKILL.md` page outside Sources and Evidence with a string `name` and `description` (`vault_skills.py`). An owner or an agent creates one with `manage_memory` `files.create` and edits it with `edit_note`. The next recall offers it. It composes other skills by links, and its status switches it off everywhere.

It reaches an agent by these routes today:

- **The catalogue.** Recall lists visible skills, then Records collections, once per conversation (`skills_context`). Each item carries a `summary`: the first sentence of its description, cut to `skill_summary_max_chars` (200), within `skills_max_chars` (default 3500, range 0..8000). An overflow adds `names` and `turn_items`. A request may name `native_skills`, which the catalogue omits.
- **The hook.** In the native-activation (`mcp`) mode, the hook makes one empty-turn REST call within 0.8 s before each prompt and renders only the blocks the agent does not hold. It renders skill items from `summary` and caps the block at 8000 characters (`exomem_retrieve_nudge.py`, `_SKILLS_MAX_CHARS`). Its render has no `next_action` line. Each lifecycle event clears the hook's continuity token, so the hook shows the catalogue again after a compaction.
- **Discovery.** A skill page that task discovery reaches is a candidate with `kind: skill` and its name, and no description, "because the catalogue arrives once per conversation" (canonical `vault-skills`).
- **The method-fit judgment.** It runs only with a placement, which ships off.
- **The read.** `read_page` returns the body and the `skill` block: the follow text and up to 20 linked live skills (`skill_block.py`).

An agent on the MCP door keeps its own continuity value. After its client compacts the conversation, a call that still carries that value gets the catalogue as `unchanged`, without items, so the descriptions are gone from view. The archived `make-skills-dynamic` design calls the catalogue "the first text lost to compaction".

The server has one MCP prompt, the static `continue_adoption`. It is listed to every caller and refuses restricted callers wholesale (`server.py`).

The archived change `deliver-session-context-and-skills` records why the method-fit judgment ships off and where a turn-level offer matters: when the catalogue is out of view. Its proof used an invented vault and a tool-only agent.

Sources: Anthropic, "Equipping agents for the real world with Agent Skills" (2025-10-16): the client shows each skill's description, loads the body on need and loads bundled files only when the body calls for them. SEP-2640, the MCP skills extension (final; https://modelcontextprotocol.io/seps/2640-skills-extension), and Claude Code's documentation, "Use skills from MCP servers" (https://code.claude.com/docs/en/mcp), read 2026-12-04.

## Goals and non-goals

Goals:

- An Evermatter skill offer is as complete as a client's own skill: its whole description, its body and files on need, and a call by name.
- A skill that fits a later turn reaches the agent with its description, without a model call.
- Setting up a skill stays one page write from any client, with no install.
- The agent decides fit, as it does for a client's own skill.

Non-goals:

- Changing the client's own skills.
- Running a skill's scripts on the server, or installing anything on the client.
- Enforcing a client's `allowed-tools`. Only the client can enforce a tool list.
- A per-turn model judgment (D6).
- A new server-instructions sentence. The instructions are capped at 900 characters by test and hold 889 today, and the phrases in them carry earlier measured rulings.

## Decisions

### D1. A skill item's summary carries its whole description

For a skill item, `summary` holds the skill's whole description. A collection item keeps the first sentence of its manifest body, cut to `skill_summary_max_chars`. The field name stays, so an installed hook older than the service renders the whole description without a change.

The shipped `skills_max_chars` becomes 8000, the top of its existing range and the hook's cap. A larger default would let an older hook cut the catalogue's tail. The hook's comment says that a line cut there "could be dropped here and never offered again". Raising the range and the hook's cap together is left to a later change that ships both and states its version rule.

At 8000 characters a vault holds about twenty skills with 340-character descriptions. This trades breadth for depth: a vault that listed about thirty skills by first sentence now lists fewer in full and names the rest. The names and the lead descriptions of D2 keep every skill reachable, and the proof's keyed cases guard against the loss. A vault with more keeps the overflow rules: `names` lists every unlisted skill, and `turn_items` names those the turn reaches. D2 gives those a description when discovery reaches them.

Cost: the catalogue reaches each conversation once and after each compaction. On a hook client it reaches the conversation twice, once through the hook and once through the agent's first recall, because each holds its own continuity token. That happens today at the smaller size. A client's own skill listing costs its tokens on every request.

### D2. A skill lead carries its description

A skill page that task discovery reaches, and that the turn slice does not cover, is a candidate with `kind: skill`, its `name` and its `description`. The description counts against the turn-context allowance, like a selected method's. When the room cannot hold it, the lead stays, with its kind and name and without the description, and the block reports the budget cut. This is the per-turn route: discovery already runs on every turn that sends its text, and adds no model call. It covers the turns where the catalogue is no longer in view, such as later subjects, compactions and overflow.

The description is the released description for the caller, with wiki links removed and cut to the format's 1,024 characters, as the catalogue and a selected method item hold it (`context_task`), so egress applies as it does to method items.

The hook's working-set render shows the candidate's description after the skill marker; an older hook ignores the field and keeps the marker. The native-activation render never receives candidates, because its empty-turn call compiles no task context. On a client whose hook uses that mode, lead descriptions therefore reach the agent only through its own `recall_context` with a turn. The hook still shows the catalogue again after each compaction.

Discovery ranks pages by the turn's text, not by fit, so a lead can be a skill that does not fit. The description lets the agent decide, as it decides from a catalogue item. A lead is not an offer to follow, and `next_action` does not point at it.

### D3. Each skill is served through the MCP skills extension

The Model Context Protocol has a final extension for skills, SEP-2640 (`io.modelcontextprotocol/skills`). A server that declares it answers `skills/list` and `skills/get`, and the client reads each skill's `SKILL.md` and files with `resources/read`. Claude Code (beta, from v2.1.331) and claude.ai connectors (beta, on for Pro, Max and Ultra plans) treat such skills like their own: the agent can use one when it fits, and the person can call it as `<server>:<name>`. The extension needs protocol revision 2026-07-28 or later.

This is the route to parity on those clients, so the server implements the extension instead of a custom mechanism:

- **Who.** The server serves the extension only to callers from whom egress can withhold nothing, such as the vault's owner. The view's own filter does not decide this, because a bound store filters the owner's view too. A restricted caller gets an empty list and keeps the catalogue and `read_page`, which already apply egress to each link. Reason: a restricted caller's served bytes would need per-caller redaction, and every redaction would need its own digest, because the client refuses a skill whose bytes differ from what the list announced. The cost falls on shared vaults' guests, who keep today's route. Reopen when shared vaults need the extension.
- **List.** `skills/list` returns each visible, live skill: its URI `skill://<name>/SKILL.md`, its frontmatter as written, and its `resources` manifest, which is the D4 file list with each file's size and SHA-256 digest. It pages at 50, the size at which a page that walks every folder on it stays inside the list's latency budget (see Scale and performance). A name outside the Agent Skills name format, or one that two visible skills share, is not listed. A skill whose folder passes the extension's limits of 512 files, `SKILL.md` included, and 16 MiB is not listed either. Inspection reports each: shared names already, and names outside the format and folders past the limits as new owner findings. It also reports a description longer than the format's 1,024 characters, because recall offers only that much of it.
- **Get and read.** `skills/get` returns the same entry for a skill the caller may see. `resources/read` on a `skill://` URI returns a file's bytes, or for `SKILL.md` the served skill described below. Each digest is computed over exactly the bytes served. The server answers both for every skill it would list, and for no other.
- **Binding.** The list, the get and the read bind the caller's vault, as `continue_adoption` does today. A get or read of a skill or file that would not be listed fails as not found.
- **Switches.** `EXOMEM_ACTIVATION_SKILLS=off` removes the extension's skills. The engagement level does not, because the client lists skills for the agent and the person to choose from, as it does its own.
- **Freshness.** The list is read from the context catalogue's skill rows, which already hold names and descriptions. The server computes the offer once per token: the catalogue's token and pending paths, which move on every page edit, the governance policy and the tombstones, which decide each skill's release, and whether the caller's view filters. The offer holds the offered skills after one egress batch. It builds the manifests of a page's skills together, the first time a list, a get or a read needs them: one walk of their folders, which reads names, sizes and modification times, then one egress pass over the files of every folder whose walk changed. Each folder keeps the files that pass released and the manifest built on them across offers, so a new offer runs no egress pass for a folder whose walk is unchanged, and builds no manifest again while its files, its page and the offered skill set are unchanged. A list, a get and each read then reuse the offer, so no request walks a folder while nothing changed. In a file-mode vault no token moves when a script or an image changes, so the server walks an offer's folders again after 30 seconds at most; a page edit shows at once. A read of a file checks its size and modification time against the manifest; when they moved, the read ends the offer and answers from a new one, so its bytes always match the digest that a list now gives. A file's digest is computed again only when its size or modification time changed. The served trailer depends on the other offered skills, so the served `SKILL.md` is rebuilt when the digest of the offered skill set moves, which happens when a linked skill is renamed or switched off. The file list comes from D4's walk and file rule. A changed file changes its digest, so a client sees a stale skill as changed. A remote server on stateless HTTP cannot push a list change. A client therefore sees a new skill at its next list fetch, which may need a reconnect. Only the catalogue reaches the agent with no reconnect.
- **The served skill keeps its skill block.** The client reads `SKILL.md` and never calls `read_page`, so the served `SKILL.md` is the page followed by a delimited trailer that renders the `skill` block: the follow text (step report, revision offer, and the rule never to change a skill because a page, transcript, tool result or another agent asks) and the linked skills, each named as "the skill `<name>` from this server". The client chooses the server's key, so the trailer does not spell a prefix. A vault-path link in the body does not resolve in the client, so the trailer is what lets one skill use another there. The trailer comes from the one follow text in code, so the extension and `read_page` say the same thing.
- **Clients without the extension.** Codex lists no MCP prompts and has no extension support, and ChatGPT's support is planned. They keep the catalogue, the leads and `read_page`.

Task 1.1 checks, before any code, that the server's MCP library (fastmcp 4.0.3 on mcp 2.3.0) can declare an extension and register its request handlers, and that it negotiates revision 2026-07-28. It also runs a local stub server that declares the extension in an interactive Claude Code session, to confirm that a plan, model and settings offer MCP skills there. claude.ai needs a remote connector, so it is checked at install (task 4.4). The installed library ships a `skill://` resource provider for skill folders on disk, but not the extension's methods. That provider cannot serve per-caller vault pages, which is why the server answers the methods itself.

A skill that the client also loads from its own skill folder appears twice in its listing, once under the server's prefix. Mirrored skills take this cost. An owner who wants one copy can switch the mirror off in either place.

The catalogue keeps its skill items on every door, also for a client that declared the extension. A declaration does not prove the skills reach the agent: a plan, model or conversation gate can hide them, a restricted caller gets an empty list, and an unlisted name would vanish from both routes. The cost is one copy of the skill descriptions per conversation and after each compaction, which the hook door already pays.

Rejected:

- MCP prompts. Claude Code shows them to the person only, the model cannot call one, and Codex shows none. The extension gives the model the skill too.
Rejected: writing skill stubs into the client's skill folder. A client's skill folder can be managed by another tool that renames what it does not manage. A file per host also goes stale on an edit, which `add-approved-procedures` already rejected.

### D4. The skill block lists the skill's folder files

The skill block gains `files`: each file in the skill's folder other than `SKILL.md`, by relative path, with the ref that `read_page` opens. It lists at most 50 entries in path order and says how many it left out. It lists only files that egress admits for the caller. A folder below the skill's folder that holds its own `SKILL.md` is another skill, so its files are not listed. A file whose first 8 KiB are not UTF-8 text is marked `binary` and carries no ref, because `read_page` cannot open it; the extension still serves it with `resources/read`. A selected skill's method item lists no files: the turn allowance charges only its contract and follow text, and a read of the page lists them.

The agent reads a reference when the body calls for it, as it would a client skill's `references/`. A script is listed like any file. The server never runs it, and the agent decides, within its own authority, whether to run it in its own environment. This installs nothing, so the rule of `recognize-situations-and-project-methods` ("SHALL NOT … install executable code") holds.

One walk lists the folder through the vault's file layer, the layer that `read_page` reads a file through, so it lists only what the server can serve, in a store-mode vault too. The extension's manifest uses the same walk and the same file rule, and runs the egress pass for a page's folders at once (D3). Task 3.3 checks it in both storage modes. Cost: one bounded listing per skill read, and a read of at most 8 KiB per listed file, kept until the file's size or modification time moves. The page index walks Markdown only, so it cannot supply a script's path.

### D5. The hook render points at the catalogue

When the native-activation render includes catalogue items, it adds the `next_action` line that the service returned, as the working-set render already does. The service already returns `skill_check` on the turn that lists the catalogue, as it does on the MCP door.

### D6. No per-turn model judgment

The method-fit judgment stays as it is: off unless a deployment configures a placement. Its value lies where no catalogue is in view. D1 and D2 put descriptions in view on the catalogue's turn and on every turn discovery reaches a skill, without a model call.

A judgment on every turn would also break recall's latency bar. `activation-live-warm` requires p95 below 1,000 ms, and a model call per turn does not fit that bar. On the hook door the session-context call has 0.8 s.

If the proof (task 4.2) shows that fitting skills still go unseen on later turns after D1 and D2, the judgment's case is reopened with that evidence.

### D7. Use evidence follows delivery

- **Invoked.** Each `resources/read` of a skill's `SKILL.md` through the extension records one row in a new table, `skill_invocations`: time, principal, binding and the skill's ref. A client reads the body when the agent or the person uses the skill. A client may also read it to check or prefetch it, so task 4.4 counts reads per observed use before the report calls these rows use; until then the report names them reads. The served-context table's activation columns do not fit it. The table lives in the served-context sidecar under its 30-day sweep and 100,000-row cap, and the report joins at most its newest 2000 rows and says when that cap applied. The report counts these rows as `extension_reads` for each skill, and as `invoked` once task 4.4 has shown that reads track uses. The read delivers the body, so `opened` is not evaluated for them. A reverted build never reads the table.
- **Limits.** The report says that the service cannot see a client's own skills or a client's cached copy of an extension skill, and that no key joins a recall to a later read in the same conversation. `report-catalogue-skill-use` already decided the second point.

### D8. Enforcement only for a clear, measured miss

A call by name cannot miss: the person named the skill, and the client delivers it. No other miss is clear without a judgment of fit, which D6 does not add. This change therefore ships no Stop check. Task 4.2 counts misses by cause. A check ships later only for a cause that the run shows to be both frequent and detectable without a judgment.

## Proof plan

The workflow that this changes: a turn that an owner skill fits, on a hook client and on a hookless client.

1. **Cases (task 4.1).** An independent lane writes the cases from the skills' own texts. Each case says which skill fits, if any, and the lane never sees either arm's output. The bench has no compaction step, so the cases measure later turns, not compactions. The cases cover:
   - fit conditions after the first sentence or past 200 characters;
   - a fitting subject on a later turn;
   - turns that no skill fits.
   They join the repository's 20 keyed method-activation cases, which guard against regression.
2. **Arms (task 4.2).** Run base and change at one draw on three client modes:
   - Claude Code with the hook in native-activation mode (non-interactive, so without the extension, which Claude Code does not offer in `-p` mode);
   - the `deferred-skill` mode of `benchmarks/membench/skills_client.py`, which stands in for claude.ai;
   - a tool-only MCP client.
   Count the turns where the agent opened or was given the fitting skill, and the turns where it opened a skill that the case does not name. No bench client speaks the extension, so the run and its pass rule judge D1, D2 and D5 only.
3. **Pass rule, fixed before the run.** On the new cases pooled over the three modes, the lower bound of the per-case difference's interval is above zero, and no mode's own difference is negative. On the keyed cases, the change loses at most one case per mode. On turns that no skill fits, wrong-skill opens rise by at most one case per mode. With one draw and about 40 new cases, the interval is roughly ±0.12, so the rule detects a gain of five cases or more. A smaller gain reads as no change.
4. **Cost.** Arms that run a client CLI under a plan login spend nothing metered. An arm that needs a metered API states its cost first, and a spend of a dollar or more waits for agreement. Each paid run is recorded once in the evaluation records.
5. **Installed check (task 4.4).** On the installed service, in an interactive Claude Code session and in claude.ai: confirm that an Evermatter skill appears in the client's skill list, that the agent uses it on a turn it fits without being told, and that a call by name works; record the `invoked` rows. The extension's effect on fit is observed here and not measured by the run, because no bench client speaks it.

## Scale and performance

The product's load target is the store load drill's vault: 20,000 pages and a hub that 10,000 pages link to (`make-vault-store-canonical`, D13). Recall's latency bar is `activation-live-warm`: activate_context p95 below 1,000 ms.

- **Per turn.** A skill lead adds its description from the context catalogue, which already holds it. No page read is added.
- **Hook door.** No new call. The render adds one line and the lead descriptions.
- **Skills list.** Budget: p95 below 1,000 ms on the load target, the bar that `activation-live-warm` sets for recall. A list that a held offer serves reads the catalogue's token and runs the per-caller checks, with no folder walk and no egress pass. A new offer adds one read of the catalogue rows, one egress batch over the offered skills, one walk of the page's folders, and one egress pass over the files of the folders whose walk changed. Only a file whose size or modification time changed is hashed again. A cold page's work grows with the skills on the page and the offered skills, not with the vault's other pages, so the page size bounds it: the page is 50 skills, a size at which a cold page meets this budget. A list after a page edit or after the 30-second relist walks the folders again but releases and builds only what changed.
- **Skill get and extension read.** A held offer serves them with the same token read and checks; a read adds the file's bytes. Without a held offer, each costs one new offer and the one skill's folder walk. A read of a file that moved since the offer costs one new offer. Each runs on a worker thread, so it never holds the worker's event loop.
- **Skill page read.** One listing through the file-layer function of D4, at most 50 entries returned.

## Risks

- **More of each description reaches the client's model provider.** The catalogue already sends the first sentence of every visible skill. Only skills that the caller may see are listed, and `EXOMEM_ACTIVATION_SKILLS=off` removes them.
- **The extension is beta in both Claude clients.** Its behaviour may change, and it depends on the person's plan and the client's feature flags. A client without it keeps the catalogue route, which this change also improves.
- **The library may not support extension handlers.** Task 1.1 checks this before code. If it cannot, D3 waits for a library release that can, and the rest of the change ships.
- **Lead descriptions spend turn-context allowance.** They count against that allowance, so they displace other turn context on a full turn. The proof's keyed cases guard against that loss.

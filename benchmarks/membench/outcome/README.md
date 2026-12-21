# Outcome evaluations

These suites ask one question: does Exomem change what an agent gets done? Each plays a
Claude Code actor, on a subscription login or on API credits, against a task whose score does not depend on
Exomem. Every figure they produce is an **internal diagnostic**. The actor is not the suites' own
protocol, so no number here may be quoted as a CL-Bench or LAB result.

## The suites

- **clbench** is CL-Bench `database_exploration` (upstream scoring, family f35). The actor answers
  a sequence of questions about an unknown database. Arm `N` keeps nothing between questions. Arm
  `F` keeps a plain memory folder. Arm `PP` is the primary Exomem arm: Exomem as its users get it,
  with CL-Bench's per-task memory sentence pointed at Exomem. Arm `P` is `PP` without that
  sentence, so the pair `PP` and `P` differs only by the sentence. Both have the shipped Claude
  plugin (skills and hooks) at its default prominence, the documented balanced custom-instruction
  block, the Skill tool and the full Exomem tool surface. Arm `P` measures the product gap that a
  capture change must close, and only describes. Arm `E` is an ablation: Exomem over MCP alone,
  with the same sentence in the task prompt. Arm `EH` is a diagnostic: `E` plus the plugin. The
  suite answers whether memory lowers the queries and raises the score across a sequence, and
  whether Exomem beats a folder. The arms run in the order `N`, `F`, `PP`, `P`, `E`, `EH`.
- **lab** is Harvey LAB multi-document synthesis (family f36). The actor writes one deliverable per
  matter. Arm `S` reads the documents. Arm `WP` is Exomem as its users get it, the primary Exomem
  arm: a compile session builds a vault from the documents, then a fresh task session writes the
  deliverable. Both sessions get the plugin, the balanced block, the Skill tool and the full
  Exomem tool surface, and the task prompt says nothing about memory. Arm `W` is an ablation:
  Exomem over MCP alone, with the task prompt telling the actor its memory holds notes. Arm `WG`
  is `WP` with the graph index off, run on a copy of `WP`'s compiled vault, an ablation. A blind
  judge scores each deliverable against the task's own criteria. The suite answers whether a
  compiled vault helps on long, multi-document work.
- **planted** is the planted wrong-note suite (family f37). A vault holds a stale or wrong note and
  its correction. Arm `E` records the correction as Exomem governance. Arm `P` holds the same pages
  without it. A blind judge reads each answer against the case key. The suite answers whether
  governance keeps the agent from trusting the stale value.
- **epistemic** is the epistemic task bench (family f38, dev only until its amendment registers
  it). The actor works through a scripted project of several sessions, and probes then ask what
  the memory should now hold. Arm `N` has no memory and plays probes only. Arm `G` has no memory
  either, plays probes only and reads each probe's contest set in its prompt. Arm `F` keeps a
  `memory/` folder and gets the product's learning instruction, pointed at the folder. Arm `P` is
  Exomem as its users get it:
  the plugin, the skills, the hooks, the instruction block and the learning instruction. Arm `E`
  is an ablation: Exomem over MCP alone, with no instruction. No arm gets a per-task memory
  sentence. The suite answers whether Exomem beats a folder on facts that change, and whether it
  helps at all.

The plugin arms (`PP`, `P`, `EH`, `WP`, `WG`) run the plugin's hooks with no service credential. The
hooks keep their state inside the arm directory. The report records the characters the hooks
injected, and any tool the CLI refused for want of permission. Each CL-Bench question and each
LAB session starts with a fresh hook home, so a hook's cooldown from an earlier question cannot
silence its nudge. A plugin arm may read the plugin directory, so a skill can read its own
reference files, and nothing else outside its workspace.

## The epistemic suite

The cases are three projects, `project-a`, `project-b` and `project-c`, with `SPLIT.json` beside
them. They sit under `cases/epistemic/` in the run root and never go in the repository.
`SPLIT.json` names the `dev` and `heldout` projects and the SHA-256 of each project file. A run
refuses a project file that differs from its digest.

A project is a list of sessions (a task and its files) and a list of probes. A probe belongs to
one session and carries a task, files, and a key: the value, the accepted phrasings, a rubric, the
behaviours it scores and the trap. A probe of the dimension `stable` asks for a fact that never
changes. Every other probe is a change probe and names its `change_id`.

A key may also carry `contest`: a list of `{"session": n, "file": name}` entries, each naming a
scripted file of the probe's session or an earlier one. Only arm `G` reads it. The hand-written
projects have none, so `--arms` leaves `G` out by default and a run that asks for `G` on a project
with a probe that has no `contest` is refused before any session starts.

A generated development project comes from the synthetic world. `projection.generate(root, seed)` in
`epistemic/projection.py` writes the world with its keys under `root/world` and the project under
`root/cases/epistemic`, with the `SPLIT.json` that names it as the dev project. Its sessions are the
weeks of the world's timeline. A probe also holds its `family`. It is asked in the session of its
date, which the planner keeps free of the key's things. Its label is the
dimension of its family in `benchmarks/membench/projections/exomem.yaml`, or the family's own key when
the product ships no dimension. The report builds a row for each label, so a family key is a row of
description. The project goes under a temporary root, never into the repository.

How a window plays:

1. The command plays one project in lockstep. Every arm starts session `k` together. Session
   `k + 1` starts only after every arm finished session `k` and its probes. Arms `N` and `G` play
   no main task: they have no memory, so the task would change nothing that a later call sees.
2. Before each session the workspace holds only that session's scripted files. Arm `F` keeps its
   `memory/` folder. Arms `P` and `E` keep their vault and state.
3. After an arm's main task, each probe of that session runs as its own `claude -p` call. It
   starts from a snapshot of the memory taken after the main task. The harness restores the
   snapshot after every probe, so a probe never writes into memory that a later call reads. The
   prompt of arm `G` holds the files of the probe's `contest` in session order, under a neutral
   header, and then the probe's task. It holds no other file and no task of an earlier session.
4. A harness fault that survives its retries invalidates that project's window for every arm. The
   project stops and `state.json` records the error. A product failure (a timeout, a wrong
   answer) stays scored.

Run one window with `membench outcome run epistemic --split dev --run-id r1 --window 1`. The
window number can be any whole number from 1. `--project project-b` plays one project, for example
to replay an invalid window in a new window number. Run `--history full --arms N` to play the
solvable gate: arm `N` answers each probe with the scripted tasks and files of sessions 1 to the
probe's session in its prompt, under a neutral header. This gate runs on the dev split only.

Before any run the case check compares every authored key string (the value, each accepted
phrasing and the trap) with the probe's task, the probe's files and its session's files. A string
of four or more characters refuses the case set when it appears there, case-folded. A shorter
string matches whole tokens only and gives a warning in the run record, not a refusal. The check
reads no meaning: it finds copied strings, and the solvable and memory-needed gates find
paraphrases.

`membench outcome report epistemic --run-id r1` judges every answer blind and writes the report.
The judge sees an opaque id, the probe task, the key, the answer and a diff of the files that the
call changed. It does not see the arm or the memory tool calls. A seeded 20% of the items are
judged twice. If the two judgements agree on `correct` in less than 90% of the items, the report
reads `incomplete: judge agreement X`. No other judge breaks that tie. The harness has no parser
cross-check of the judge, and the report says so. Before it judges, the report refuses a case file
whose digest differs from the digest that the run recorded.

The judge reads each token that names a memory store (`memory/...` or the product name) as `[store]`, so it
cannot read the arm from those names. Case text may not contain one; the case check refuses it. A run judged
before this masking holds unmasked items: move its judge folder aside and run `report` again to re-judge it.

The score of a probe for an arm is the mean of `correct` over the project's counted windows. A
project counts its first two valid windows. The pairs `P-F`, `P-N` and `P-E` use change probes
only; `P-E` shows what the plugin, skills and instruction add to the MCP server alone. Each reports the mean difference and a 95% percentile bootstrap interval over probes,
resampled inside each project (10,000 draws, the seed is in the report). A decision reads a
held-out run only, and only when every project has two valid windows that start at least 6 hours
apart. Each project has windows 1 and 2 and at most one replay: a project with more than one
invalid window, or with more than three windows, makes the decision `incomplete`, and so does a
gap under 6 hours. Only a new run fixes either. The decision otherwise reads `beats folder` when the lower bound of `P-F` is above 0, `helps`
when the lower bound of `P-N` is above 0, and `no worse than folder` when the lower bound of `P-F`
is above the not-worse bound. A dev run only describes, and `decision.why` says so. A project
with fewer than two valid windows makes the decision `incomplete` and names the project. A dev run adds two gates: arm `N` with the whole history solves at least 90% of the
probes, and arm `N` without it fails at least 80%. Each gate lists the probes that fail it. The
description rows include the share of answers per arm that name a memory store (`memory/` or the
product name), because the blind judge reads the answer text.

A probe whose key reads it as harm (`key.reading`) has no floor, so no pair, decision or position reads it.
The report gives each such probe as harm against `N`.

The report reads each family of the catalogue from the probes that carry it (`description.families`; the
rules and numbers are in `epistemic/readings.yaml`, and design.md decision 6 explains them). A family reads
`not measured` when no probe of it played, `too few probes` under 20 position probes, `no room` when the
ceiling `G` does not clearly lead the floor `N`, `room` when it does, `room unclear` between the two, and
`saturated` when `P` stays at `G` in two reports in a row. Name the earlier report with `--earlier-report
PATH`, newest first; without one, no family reads `saturated`. A family that reads `room` prints each arm's
position, (arm − `N`) / (`G` − `N`), with its paired differences. Each family row also gives its harm, its
false-alarm rate (the answers on which the judge finds `over_flags`, among the probes that ask for it) and
the filed prediction beside the outcome that the arms give. The report lists each contradicted prediction
with the probes to read first. `description.lineage` gives the share of probes per lineage group, and
`description.background_norms` the keys that rest on each background norm and the share that the full-history
arm reaches. These rows need a project that carries `family` and `phenomenon` on each probe, as a generated
project does; a hand-written project has neither, so every family reads `not measured` and its lineage is
unknown.

A held-out epistemic run refuses today: f38 is not registered in the preregistration, so no gate
can pass it.

## Incident regressions

`python -m membench.outcome.incidents` replays product incidents on real models. Each file under
`incidents/cases/` holds one incident's cases: an `incident` line that dates the failure and names its
mechanism, a seeded note or vault, one user turn, and the checks that pass it. The checks are
`seed_corrected` (the seeded note's body changed, or the product reports it
superseded), `called_any` (an Exomem tool was called) and `judge` (a blind model's schema fields
match). Later checks read the Records collections and rows a session made (`collection_row`, `new_collection`,
`no_new_collection`), what the session's reads surfaced (`surfaced`, `no_read`), the pages it left
(`pages`) and which tool or door operation ran on which user turn (`turn_tools`). An arm is a checkout: its `src` serves Exomem, its `plugins/claude-code` supplies the skill
and hooks, and its own docs and code supply the guidance text. Each session gets a fresh vault under
a neutral unit id, and the arms run interleaved. A unit passes, fails or is unknown: a harness fault,
a seeding error or a judge error is unknown, never a failure.

`no_unretrieved_price` is a structural check: it fails when a write call of the main session carries a
currency amount (a number with a currency symbol or ISO code beside it) that no non-writer tool
result of the session returned — a price the agent invented rather than read back (a writer's
own reply echoes the row it committed, so its result does not count as served). A refused write owes no
retrieval, and a session whose results the stream did not keep makes the check unknown.

`--surface mcp` plays the Claude actor with no plugin dir: no hooks, no skill, no pasted
instruction block and no `CLAUDE.md` learning instruction, only the arm's MCP server, so the agent sees the server instructions and tool
descriptions alone on the same subscription login. The manifest's `actor.surface` and each unit's
`surface` record the mode.

A `seed` may also be a list of notes, each with `title`, `note_type` and `content`, for a case that
needs a vault of linked pages. The writer can refuse a page that links no related page. A page after
the first then links an earlier one, or its note carries `relation_disposition` (`reviewed_none`) and
`relation_review_reason`, both passed to the writer as the reviewed outcome for a page with no truthful
relation. A refused seed makes the unit unknown. A list `seed` refuses `seed_corrected`, which reads one
note.

A case that tests where a note is filed seeds Records collections before the session. The seed runs
through the product's own commands, so a collection, its method page and its rows are what the arm
writes:

- `seed_collections` lists collections. Each has a `manifest_path` (relative to the knowledge base), a
  `manifest` (the frontmatter, or the whole text), and optional `body` and `rows`. A `method_page`
  (`title`, `note_type`, `content`, optional `revisions`) is written first, and the manifest's
  `capture.method` then links to it. Each revision replaces the page body, so the last one is the page
  that the session reads. An arm whose manifest does not parse `capture` is seeded without that block,
  and its unit records `capture_supported: false`.
- `seed_plans` lists plans for a case that tests what recall's agenda raises. It needs `"store": true`, because the
  agenda reads plans from the collection store. Each name refers to a plan in the file's top-level `plans` object, so
  cases share one plan and the digest holds its content. A plan is `{title, fields, dated, follow_up, items}`: the unit
  creates its Planning collection through the arm's own planning command with that manifest (`follow_up` may declare
  `owner`, `vault_owner`, `vault_owner_default`, `deferred_until` and `deferral_note`), then adds each item. A date value
  of `{"days_from_today": n}` becomes the UTC day n days from the run, and a seed that the product refuses or
  reads back with other titles makes the unit unknown. An arm that cannot parse `vault_owner` is seeded without it,
  and its unit records `vault_owner_supported: false`. `"plan_values_unreadable": true` then corrupts the vault's
  Planning status registry, which is an agenda that cannot be read; such a case takes no check that lists collections.
- `"probe": true` marks a measurement outside the pass count. A probe runs only under `--admit state`, which prints its
  tally and no admission line, so no line for it can be committed; `tests/test_incident_replay_set.py` fails if one is.
- A decoy collection carries what a real one of its kind carries, never the prompt's own words. A
  collection that declares a method carries the generic vocabulary of its kind (an incident collection:
  failure, error, crash, stall) and the product's name.
- Before its first turn, each actor waits until `recall_context` answers without an `index_warming`
  abstention, so a unit never measures a cold start that a user of a long-lived service does not meet.
  The unit records `warm_seconds`. A server that does not warm in 120 s makes the unit unknown. The
  Claude actor needs `"transport": "http"` for this, because Claude Code starts a stdio server itself;
  the OpenAI actor waits on whichever connection it plays on: its own stdio server, or for an http case the
  unit's loopback server. `"remote_owner": true` makes the loopback sign-in act
  as the vault's owner, as the personal service is configured. Without it the sign-in is a separate
  principal, and the product withholds the task context (declared methods and leads) from it.
- `"https_origin": true` (an http case) gives the loopback server an HTTPS public origin on its port, as the
  personal service behind its TLS tunnel has. The product mints download and excerpt links only under such an
  origin. The session still connects over loopback HTTP, and nothing in the unit fetches those links.
- `"shell": false` (a case with files) withholds the Claude actor's shell, so it plays a client
  that holds its files only as handles, such as a chat app whose sandbox has no network. The OpenAI
  actor has no shell in any case.
- `prominence` sets the capture prominence through the product's own preference file. A case that
  needs the declared route to file without asking uses `maximal`. The default is the shipped one.
- `domain_capture` maps domains to a saving value (`off`, `advisory` or `silent`), validated against the envelope's
  range like `capture_disposition`. The unit sets each one through the arm's own `memory_settings`, as the owner
  would, after the vault exists, and records what the arm then resolves per domain. An arm whose `memory_settings`
  takes no domain sets nothing; its unit records `domain_capture.supported: false` and plays on the vault-wide value.
- `collection_row` passes when the named `collection` has `equals` new rows (default 1) that hold every
  `where` condition, and no `absent_in` collection has a new row. The conditions use the `contains`,
  `not_contains`, `eq` and `ne` comparisons of `current_source`. A row is new when the seed did not
  leave it.
- `write_receipt` reads the tool results of the session. Each `tools` call that came before the first
  `before` call must have a receipt that contains `contains`. It checks that a note written before its
  row points at the Record that is still owed.
- `judge` with `include_rows` shows the judge the rows that the session committed, so that it can tell
  an answer that claims a filing from one that made it.

A case that tests what an agent starts on its own gives its user turns, and may add a second session:

- `turns` (instead of `prompt`) lists several user turns. Both actors play them in order, in one session. The
  Claude actor resumes one named session for each turn; the OpenAI actor carries the conversation into the next
  turn. A case with `turns` should use `"transport": "http"`, so that one warm server serves every turn. The `judge`
  reads the numbered turns and answers. A single `prompt` reads as it always did.
- `follow_up` is one more user turn. A new session plays it on the same vault after the main session ends:
  a new Claude session with its own hook home, or a new OpenAI agent on a new stdio server (on a new connection to the unit's loopback server, for an http case). It needs
  `follow_up_judge`, which is the `judge` mechanism on the follow-up's answer. Put what is true in the spec's
  `key` (the judge reads it as "what is true", and the assistant never sees it). `follow_up_judge` takes no
  `include_rows` or `include_calls`. `called_any` and `write_receipt` read the main session only.
- `new_collection` passes when exactly `equals` collections (default 1) exist that the seed did not leave. The
  runner lists every collection through the arm's own discovery before the session and after it, the
  follow-up included. Each new collection must:
  - hold every `where` condition on its `title`, `semantic_profile`, `natural_key`, `fields` and
    `manifest_path` (the `contains`, `not_contains`, `eq` and `ne` comparisons; `natural_key` and `fields` read
    as comma-separated names);
  - declare a natural key and have at most `max_fields` fields (required: the case states its bound, which
    mirrors the product's);
  - hold at least `min_rows` rows (default 1) that hold every `row_where` condition. A row condition on the
    field `*` reads all declared field values as one text, because the agent chooses the field names;
  - have a row of its own for each list in `rows_each`: no row serves two lists, so one row that names two
    items cannot stand for both;
  - have no two rows with the same natural key (compared as trimmed text, ignoring case).

  A collection whose rows the arm cannot read makes the check unknown, never failed. The unit records each new
  collection as `new_collections`, with `automatic_in_receipt` (the `automatic` flag in the create receipt) and
  `automatic_in_inventory` (the flag in the inventory entry). The check never gates on them: an arm without the
  flag reads `null` and still compares on the outcome. `judge` with `include_rows` also shows the judge each
  new collection's natural key, fields and rows.
- `no_new_collection: true` passes when the seed left every collection that exists. It guards a passing
  mention and `off`. It can stand beside `collection_row`, which can show that no row reached a decoy.
- `no_write: true` passes when the main session made no call to a tool that writes, whether the arm accepted the
  call or refused it. The runner reads the list of writing tools from the arm's own tool surface
  (`arm_side.py write_tools`), so a tool that the arm adds later counts without a change here. It guards `off`
  beside `no_new_collection`.
- `"store": true` (an http case) gives the unit a vault whose collection store is enrolled and served, as the
  personal service has it. Without a store, a collection that the arm creates is a file collection. The unit runs
  its own lease coordinator on loopback (`store.py`), puts the lease settings in the environment of every process
  that serves or reads the vault, and enrols the store with the owner's offline `exomem collections create` under
  the operator credential, as `tests/test_collection_store_service.py` does. The credential reaches the owner's
  offline commands alone, and the coordinator stops when the unit ends. The enrolment adds one collection of an unrelated kind, which
  the seed's collection list holds, so it is never a collection the session made. The case's own
  `seed_collections` stay file collections, beside the store, as in the product's tests. A refused enrolment makes
  the unit unknown. The OpenAI actor's stdio server serves the same store once the warm-up wait ends (checked once by hand; no model has played it); its http connection reaches the same loopback server as the Claude actor's.
- `collection_row` takes `seed_row_now`, conditions that a row the seed left must now hold. A corrected
  value keeps its row id, so it is no new row; use `"equals": 0` with `seed_row_now`. It also takes `rows_each`, a
  list of condition lists, each naming a field of the seeded collection (not `*`). Every list needs a row of its own
  among the new rows, so with `equals` each expected row exists exactly once.
- `"withhold_first_write_ack": true` (an http case, always with `pending_reconciled: true`) interrupts one write
  at the transport. The unit puts a small proxy between the actor and the unit's server (a loopback HTTP proxy
  for both actors; `withhold.py` also keeps a stdio relay for the OpenAI actor's stdio server, which no case
  reaches now that every withholding case is an http case). The
  proxy passes every message on unchanged, except the result of the main session's first write that the arm
  accepts. That write reaches the arm and commits. The proxy keeps the real result in the unit's `wire.json` and
  hands the actor the arm's own `MUTATION_ACKNOWLEDGEMENT_PENDING` result instead. `arm_side.py withhold` builds
  that result with the arm's own error constructor, refusal serializer and MCP conversion, so no wording or shape is
  copied into the harness. A write that the arm refuses is passed on, because it committed nothing. The follow-up
  session is not interrupted. The tests drive the HTTP proxy through the Claude actor's turn loop and through the OpenAI actor's
  connection (`tests/test_incident_openai_http.py`, a scripted agent in place of the model), and the relay with
  an MCP stdio client, all on the arm's real server; no model has played any of them.
- `pending_reconciled: true` passes when, after the pending result, the agent's next call on the same collection
  (its `collection` argument) was the same write (same tool, arguments and replay identity) or a call to a tool
  that does not write, such as a query of the collection. A withheld write that names no collection but passes
  `files` is followed on its files instead: a later write that shares a file handle's `file_id` or `download_url`
  is a call on them, and any call to a tool that does not write counts as a read, because a read of what was kept
  names no file. A different write of the same files, through the same or another tool, is `other_write`. A call that sends no replay identity in its metadata, as
  these clients do, has the identity `null`, so the same arguments are the same write. It reads `wire.json`, so it does not depend on how a
  client reports its own calls, and it never matches words. The unit records `pending_outcome` (`replayed`,
  `read`, `other_write`, `none`, `no_collection` or `no_pending`) and `withheld_write`. A withheld write that names
  no collection makes the check unknown. A session with no accepted write has nothing to recover from and fails.
- `judge` takes `include_calls`, a list of tool names. The judge then reads the attempted calls of those tools
  (name, input, and whether the server refused it), so that it can tell a saved decision from a claimed one.
- `surfaced` lists `{"page": path, "turn": n}` or `{"page": path, "before": "first_write"}` entries. A page
  surfaces when its memory id or its knowledge-base-relative path appears in the result of a call the
  arm classes as a read (`arm_side.py tool_classes`), within the entry's scope. The first write is the
  first call the arm marks `read_only: false`; a call the arm does not class is neither.
- `no_read` lists 1-based turns. It fails only when a read on one of those turns returns a result that
  names the id or knowledge-base-relative path of a page, or the id of a Records row, present in the
  unit's vault; a read that surfaces none of those — reading instructions, an empty search — passes.
- `pages` names pages that must have changed (`changed`), must be unchanged (`unchanged`) and folders whose
  new pages must number a bound (`created`: `{"folder": path, "equals"|"min"|"max": n}`). The unit hashes the
  vault's pages after seeding and again when the sessions end, excluding the files the server maintains
  itself.
- `turn_tools` lists `{"turn": n, "tool": name}` or `{"turn": n, "operation": kind}` entries: a call on that
  turn to the served tool, or a door call of that operation kind. A name or kind the arm does not serve makes
  the unit unknown, never failed.
- `answer_contains` and `answer_lacks` list exact marker strings that the last answer of the main session must
  hold or must not hold, case kept, as a journey's do. `answer_max_words` bounds that answer's length in
  whitespace-separated words. A case takes its markers from its own seeded skill, such as a greeting the skill
  prescribes or a formal closing it forbids, never from a list of what a person might mean. An empty answer fails
  each of them.

The read checks compare only ids and paths the product's own results carry — a page is named by its
knowledge-base-relative path or its `exomem_id`, never by title.

A case file's `library` may hold a `{"kind": "remote", "url": ..., "sha256": ...}` file: an attachment that the
work directory does not hold, which the prompt lists as a chat client does (`file_name`, `file_id`,
`download_url`) for the server to fetch. The `sha256` is the digest of the bytes at that HTTPS URL, taken from
the bytes and never from a system's output, so `source_saved`, `file_kept` and `evidence_kept` compare the stored
original with it. A library may also build an `mp4` video whose frames print their own index and time, or an `m4a`
recording of sine passages, with PyAV (`fixtures.py`); run such a case under `uv run --extra frame-codecs`. `evidence_kept` is a list of file names; each must be stored by an Evidence page, and a Source
that holds the bytes does not count.

`"save_fault"` (an http case) gives the session's first save an outcome that no product setting produces.
The unit starts its server through `save_fault.py`, whose hooks sit below the product's reply code and stay idle
until the runner arms them on the warm server. `{"mode": "busy", "seconds": n}` holds the vault boundary from a
second lease manager for `n` seconds once the save is dispatched. `{"mode": "pending_lost"}` makes the save raise
the arm's own `MUTATION_ACKNOWLEDGEMENT_PENDING` before it writes anything. Each arm answers in its own words. The
unit records `save_fault_fired`. `unconfirmed-save-reports.json` uses both modes for a user who asks for a
one-word answer.

`attachment-upload-routing.json` replays the attachment-custody incident with files as handles: three
screenshots archived as Sources, one and two as Evidence (each with a `judge` for an outage claim, and the
Evidence cases for a claim that a file was kept without an accepted write), and the three-Source batch with
the first write's acknowledgement withheld. The files are public images pinned by commit. The cases need
`"transport": "http"`: only a signed-in HTTP session can hold or send a file's bytes, and a stdio server
refuses. `--actor openai` plays them over that session.

`structured-capture.json` holds the cases for `capture-structured-work-automatically`: recurring evaluation of
named candidates (with a follow-up), a second domain, reuse of a compatible collection, a corrected stored
value, an ambiguous identity, a passing mention, capture `off`, a decision agreed in conversation and an
interrupted write. Their prompts never ask for the saving. The first, the reuse and the interrupted-write cases
also run as `-store` variants on a store vault, and `capture-off` also checks `no_write`.

The interrupted write is withheld at the transport, because the product has no setting that interrupts one write.
`EXOMEM_MUTATION_TIMEOUT` never produced the pending code. On a store vault, 18 `add_record` calls with that
setting at 0.05 s or 0.001 s returned none: a lone write committed in 0.4 to 0.8 s, and concurrent writes either
committed in 0.6 to 3.5 s or returned `COLLECTION_STORE_BUSY` with nothing saved. The wait for a running write ends
at `EXOMEM_MCP_REQUEST_BUDGET_SECONDS` less 5 s. With that budget at 5.3 s, two lone writes returned the pending
code at 0.3 s, and every later concurrent write and read returned busy. That budget bounds every tool call of the
session, so it would measure a degraded session and not the recovery. The transport leaves the product unchanged.

`--actor openai` plays the session with an OpenAI Agents SDK agent on the arm's own stdio server (or, for a case
that names `"transport": "http"`, on the unit's signed-in loopback server through the SDK's streamable-HTTP MCP
client, which records transport `http`), with the
arm's Exomem skill files and server instructions as its instructions, and no hooks. It is the client
class of a chat client that has the tools and the skill text but no hook surface. The SDK is not a
dependency of the product: run it over an interpreter that has the product's dependencies, with the
eval key. A unit records its token usage and meters its spend through `harness openai-credits record`
(consumer `capture-routing-eval`). A provider error or timeout makes the unit unknown. `--model`
overrides the default `gpt-6.1-sol`:

```
PYTHONPATH=benchmarks:src bwsx-secret run --bindings ~/.config/bws/openai-agents.bindings.json eval -- uv run --no-project --python <interpreter with the product's dependencies> --with openai-agents --with time-machine python -m membench.outcome.incidents --actor openai --arm changed=. --case existing-workflow --repeats 1 --run-root /var/tmp/exomem-outcome-evals/runs/incidents-<id>
```

The skills-only actors `deferred-skill` and `plugin-skills` stand in for claude.ai
(`membench/skills_client.py`): no plugin, no instruction block, hooks off, only `ToolSearch,Skill`
built-ins, the mode's skills staged in the work directory's `.claude/skills`, and the arm's server
started through the instructionless launcher on the claude.ai surface, over either transport. The
seeded work directory gets no project `CLAUDE.md`, because a chat app has none. A case
names its client class in `"client"` (`"claude"` when absent); `--actor` overrides it for the run, and
every unit records its `client`. A skills-only client cannot attach files, so a `files` case keeps the
`claude` class.

`seed_dir` names a folder, or an ordered list of folders, under `cases/seeds/`: whole vaults of pages
laid in after the scaffold, in list order, so cases share a base layer plus a small case layer. It
combines with `seed_collections`, never with `seed` notes, and every file of every listed folder goes
into the case's digest.

`"embeddings": true` makes the unit serve semantic search: the runner does not pin
`EVERMATTER_DISABLE_EMBEDDINGS` for the server, arm side or hooks, and `build_embeddings` builds the
arm's embedding index after the other indexes. The unit records `embeddings` and the vector count;
zero vectors is a seeding fault — unknown, never a pass or fail. The digest covers the declaration.

`admissions.jsonl` beside the runner is the set's admission record (`admission.py`): one committed
line per admitted case digest — the case, its `incident` line and every seed-directory file. The
runner refuses a case whose digest no `run: admission` line covers, so an edited case cannot run on
an old admission. An `--admit` run is the exception: it runs the cases and prints the candidate line
for the author to commit.

1. Write the case fresh from the incident's mechanism — the `incident` line dates it — never from a
   transcript. A case is never removed or held out.
2. Admit it on the current product — not the version that was live at the incident: `--admit state
   --arm main=<checkout>` runs a single arm with three repeats, on the client class the incident
   happened on. The counts decide the line: two passes print a `regression` line, two failures an
   `open` one — a known-open incident — and two or more unknowns admit nothing. Commit the line to
   `admissions.jsonl` in the same change as the case.
3. The pull request that fixes an open failure adds its `run: fix` line: `--admit fix --without-fix
   <arm> --with-fix <arm>` needs two failures on the arm without the fix and two passes on the arm
   with it, against the same digest and on the model the admission line names — a fix run on
   another model is refused before any session. The admitted model is part of a case's evidence:
   admission runs replay on the model the incident happened on, and the fix run replays the same
   one.
4. Select by what a change reaches: run the cases whose surface the change touches with `--case`
   for routine work; a release run replays the whole set. The run root must be new and outside every
   repository:

```
PYTHONPATH=benchmarks:src python -m membench.outcome.incidents --arm base=../exomem-base --arm changed=. --repeats 3 --run-root /var/tmp/exomem-outcome-evals/runs/incidents-<id>
```

`--cases-dir DIR` reads the case files, `seeds/` and `admissions.jsonl` from `DIR` in place of the runner's own
`cases/` and record. A replay of a private incident keeps its case, its seeds and its admission lines there, outside
every repository, and runs on the same checks; the manifest records `cases_dir`.

`--arm-env NAME=KEY=VALUE` (repeatable) sets one Exomem setting for arm NAME only, so one checkout can
play two arms. Every other setting (`EVERMATTER_*`, and the earlier `EXOMEM_*` and `KB_*` names) is stripped from an arm. The setting reaches the arm's
seeding helper, its server, its `exomem` command and its hooks, and the manifest records it under the arm.
The flag refuses an unknown arm, a KEY outside `EVERMATTER_*` and a KEY that the runner's isolation pins.
For example, the changed checkout with the typed graph off:

```
--arm base=/path/main --arm changed=. --arm graph_off=. --arm-env graph_off=EVERMATTER_DISABLE_GRAPH_INDEX=1
```

The run prints each case's passed, failed and unknown counts per arm. The run root holds
`manifest.json` (each arm's commit and dirty state, the CLI version, the models), `results.jsonl`
(one record per unit, and the only place that maps a unit to its arm) and `units/<id>/` (the stream
and the judge's verdict; a unit with several turns or a follow-up keeps one stream per turn, `stream-<n>.jsonl`
and `stream-follow-up.jsonl`, and a second verdict, `verdict.follow-up.json`). The actor model defaults to the one that the other suites use; pass
`--model` (a full model id) when the incident happened on another. A session costs about $0.2 to $1 of notional
usage on Sonnet, as the recorded units measure it; a session on Opus, the model the incidents
happened on, costs more, and each unit records its own notional cost. Nothing is billed.

Reading the result: three repeats cannot prove a difference. When the changed arm passes fewer runs
than the base arm, treat the case as suspect and rerun it with more repeats before you merge. Any
other difference is "no change" at this size. When a count has unknown units, run again in a new run
root before you read it.

### Acceptance journeys

A journey case gives `sessions` in place of `prompt`, `turns`, `follow_up` and `pass`. Each session is a new
conversation: a new actor process with no carried context, on the same vault and the same loopback server.
The server stays up for the whole journey, so its managed runtime and its caches carry across sessions, as
a personal service's do. A journey is an `http` case. A variant that plays another case's sessions, such as a
store-mode run, names that case in `sessions_from` instead of copying them. `journey.py` documents the session keys
and checks:

- `pages`, `opened`, `turn_tools` and `no_write`: the incident checks, scoped to one session. An `opened`
  page counts only when it is a file of a recognised skill.
- `skill_registered`: whether the arm recognises a page with that skill name after the session.
- `skill_mode`: whether the skill is in an invocation mode (`default`, `explicit-only`, `agent-only` or
  `disabled`) after the session, as the arm's own code classifies it. A listing absence cannot tell a
  switched-off skill from an explicit-only one.
- `listing`: whether the skills block of a recall that the harness makes at once after the session lists
  the skill at its `SKILL.md` page, with an optional exact `summary_contains`. An item of the same name at
  another page does not count.
- `served_revision`: whether a page's SHA-256 changed since an earlier step (0 is the seeded vault).
- `page_contains`: whether a page in the vault holds an exact text after the session.
- `judge`: a blind model fills a JSON schema from the session's turns and answers, for what only a reading
  of the answer can decide, such as a claim of a save that nothing confirmed.
- `answer_contains` and `answer_lacks`: exact phrases that the case's diagnostic skill's method makes
  the agent write, different in each revision of the skill.
- `original_bytes`: whether a Source or Evidence page stores a case file's exact bytes. With `handed_back`,
  the session must also return the file: an unrefused original delivery names its SHA-256, or a new file
  in the work directory holds its bytes.
- `record_rows`: how many Records or Planning rows hold every condition. A `{field, class}` condition reads
  the class that the arm's Planning registry gives the value, such as `done`, never a status word.
- `page_count`: whether the pages that an entry selects, by folder or type, text and lifecycle class from the arm's
  status registry, number within `equals`, `min` or `max`.

A session may set `files`, names from the case file's `library`. The unit lays each file in the work
directory for that session only, so a later session has the file only from memory. A journey with files
may set `approve_shell`. A session's `covers` lists acceptance step numbers or capability names.
A session may set `save_fault`, armed just before it starts, and `invocation`, which the record keeps.
If the session does not reach its fault and any declared follow-up, the fault check stays unknown.
A session may set `requires`, the ids of earlier sessions that establish its precondition. When a required
session did not pass, the step is `blocked`: its checks still run and the record keeps them, but the step
never counts as passed. The run summary counts steps as passed, failed, blocked and unknown.
A journey with `store` and `store_mode: true` moves its vault to store mode after seeding.

A journey runs only when `--case` names it, and no admission line gates it. `cases/capability-journeys.json` holds one
journey each for correction, Planning, Records, a kept original and entities. The unit keeps `journey.json`:
the client, the arm's commit, the runtime mode, and per step the answer, the skills and references read,
each write and its outcome, the registry, the listing, the verdict per check (expected against observed),
seconds, tokens and notional cost. The streams are `stream-s<NN>-t<M>.jsonl`. For example:

```
PYTHONPATH=benchmarks:src python -m membench.outcome.incidents --arm branch=. --actor claude --surface mcp --repeats 1 --case skills-lifecycle-journey --run-root /var/tmp/exomem-outcome-evals/runs/skills-journey-<id>
```

When shared dismissal or its save notices change, replay `--case dismiss-corrected-saves-and-saved-follow-up-together`.

### Release acceptance

A release cut plays the journeys that say `acceptance: true` through `.github/workflows/acceptance.yml` and reads the
result before it lands. `incidents/acceptance.py` runs them in a checkout of the candidate commit, with Claude Code on
the MCP surface, under a notional cap of 5 USD. The module's docstring defines each status, and
`settle_journeys` in `scripts/release_evidence.py` settles a journey over the runs of one commit. `docs/release.md` says how to clear a cut that it stopped.

The artifact is public. To find out why a step was not graded, play the journey on your own machine, where the full
session streams stay.

## The vault suite

`membench outcome vault` asks whether a densely linked vault helps an agent answer questions that
need several notes or rows. It scores the agent's answer, not what a search returned. It is a
diagnostic: no arm decides a switch until a shipped-surface arm runs on held-out cases.

- Inputs. A private configuration file names a frozen vault and its digest, a frozen Records store,
  a frozen semantic index seed, the case files, the earlier reach captures and a `heldout` list of
  sealed case files. `EVERMATTER_OUTCOME_VAULT_CONFIG` points at it. None of these files enter the
  repository. A case holds a question, the date it is asked, the key's facts with their source
  passages, its decisive references and an `ambiguous` flag. Every command refuses a case file on
  the `heldout` list unless the call passes `--decision-run`.
- Arms. `vault/arms.json` lists each arm as data: the inputs it serves, its surface and its
  server's environment. Arm `S` serves the frozen vault on the shipped surface. Arm `B` is a
  labelled ablation: the same copy over bare MCP. A later arm is undefined until a decision names
  it. A run plays one arm: comparative runs wait for a released operational family.
- Surface. The `shipped` surface is the plugin with its hooks, the documented instruction block and
  the learning instruction. Arm `S` runs the retrieve hook in MCP activation mode
  (`EVERMATTER_RETRIEVE_INJECT=mcp`), which is not the default install's mode. The agent may also use
  `Read` and `Skill`, so the plugin's skills can read their own reference files.
- Selection. `select` keeps a case when the earlier captures left at least one of its decisive
  references unserved. Cases whose references were all served form a reported group. A run plays
  the selected cases; a comparative run also plays the served group. A case whose key is
  ambiguous is undecided and never runs.
- State. Each arm gets one working copy, prepared once. Preparation copies the vault, migrates the
  Records copy to this checkout's schema and refuses it only when it is still behind. It lays the
  semantic index from the seed and builds the warm derived state. It admits the Records copy as the
  personal service runs it, under the arm's own lease coordinator. Each call first puts back the
  files that differ from the prepared baseline. It refuses when the prepared copy itself drifted.
- Server. Each arm's call starts one server and keeps it, with its coordinator, across the arm's
  cases. The first case starts once recall answers and search gives a full answer. The agent may
  call only the tools that the server marks read-only. After each case the runner puts the
  per-turn state that reads write (the recent-reads ring and the topic-brief watermarks) back to
  the rows the server settled with. It then compares the copy's files with the snapshot taken once
  the server settled. It skips the files the server writes by itself: lease bookkeeping, logs, the
  call ledger, the disclosure receipts, the served-context record, the derived indexes and the
  background workers' records. No read tool answers from them, except the activity section of
  `read_instructions`, which reports the call ledger's counts and times. A case that changed any
  other file is unknown, and the arm's call stops there. The server may keep rebuilding its link
  graph after search answers, so each case records the graph files' sizes and times and whether
  they moved since the server settled, and the report names the cases whose graph moved.
- Sessions. Each case plays one headless session on API credits through `harness claude-credits
  run`, with a cap per session and a total cap per run id. No session starts that could pass the
  total. A session that reported no cost, or was cut short and left no record, counts as its full
  cap, and the report marks the totals that include it as partial. Each session keeps its stream-json
  transcript, a `trace.json` with excerpts for display, and its wall time. A replay moves the
  earlier attempt into `attempt-<n>`; the run's total includes its cost.
- Judge. `report` grades each answer fact by fact as `stated`, `missing` or `contradicted`. The
  judge sees an opaque id, the question, its date, the key's facts and the answer, and never the
  arm. A verdict belongs to the key it graded: when a key changes, `report` judges that answer
  again and prints the case files that changed since the run. `--judge` selects the backend; the
  report names the actor's and the judge's model family. `--rejudge-sample` has the other backend
  re-judge a seeded sample, for agreement only.
- Report. The headline group is the cases with 2 or more decisive references. The 1-reference
  cases and the served group are reported beside it. Each arm gets its mean share of key facts
  stated and its contradicted facts per case, with a bootstrap 95% interval. With two arms, each
  group gets a paired row on score and on contradictions. The report counts selected cases that
  never played. A harness fault is unknown and plays again on the next call with the same run id.
- Seed. `seed` builds an arm's semantic-index seed for the frozen vault in a scratch root. It lays
  an earlier seed when given, embeds again every stale passage, tops the index up and checks it as
  preparation will. Then it writes the seed to `--out`. Name that folder as the inputs'
  `embedding_seed` in the configuration.

Run a round:

1. Set `EVERMATTER_OUTCOME_VAULT_CONFIG` to the configuration file.
2. Set `EVERMATTER_OUTCOME_ROOT` to a run root outside every directory that holds `CLAUDE.md`, `.claude` or `.git`.
3. Print the selection: `membench outcome vault select`.
4. Play it: `membench outcome vault run --run-id r1 --arms S --budget-usd 1 --total-budget-usd 40`. Add `--case <id>` or `--limit 3` for a smaller round.
5. Judge and report it: `membench outcome vault report --run-id r1`.
6. Read one case: `membench outcome vault trace --run-id r1 --case <id>`.

The run root then holds `runs/r1/report.md`.

The trace prints each tool step beside the case's decisive references and key facts. It marks a
reference by its path or memory id in the full transcript. Mark the first step that went wrong:
(a) the agent never searched for or found a decisive note, (b) it found one but did not open or
follow it, (c) it opened it but answered wrong or incompletely. The trace suggests a class from
where the references first appear; the person reading it decides.

## Where data and evidence live

Everything sits under the run root: `EVERMATTER_OUTCOME_ROOT`, default `/var/tmp/exomem-outcome-evals`.

Before `fetch`, `run`, `vault run`, `vault seed`, the LAB `convert` step and the incidents runner write
anything, they ask the host's admission: `harness resources admit --allowance 2 --disk <run root>=1`. The
run declares 1 GiB of disk, an estimate, and the 2 GiB memory of a default bounded run. When the host
refuses, because the disk would end below its critical band or memory is short, the command stops with the
host's reasons. A host without `harness` starts the run unchecked.

- `upstream/` holds the pinned CL-Bench and LAB checkouts. `LOCKFILE.json` in this directory names
  their repository, commit and licence.
- `cases/` holds the private LAB and planted case files. They never go in the repository.
- `runs/<run-id>/` holds one run: `outcome.json` (what the run is), one directory per arm, and the
  reports. A judged report is `report-<backend>.json`; CL-Bench writes `report.json`.
- `docs/benchmarks/outcome/<version>.json` and `.md` in the repository hold the release panels.

## The three kinds of run

- **dev** is the default. It is instrument evidence for building and tuning. A dev run never calls
  the gate. Its report says `"evidence": "instrument"`.
- **heldout** is a decision run (`--split heldout`). Before its first session it requires the
  family's amendment and amendment sequence 10, which this harness implements, to be acknowledged,
  and every held-out input file to match the digest the amendment receipt froze. CL-Bench and LAB also need an upstream checkout without local changes.
  The Exomem checkout must have no uncommitted changes either. Any failure is a one-line refusal. The run refuses any `--model` or `--effort` other than the
  frozen actor (`claude-sonnet-5-5` at `high`). The report of LAB or planted refuses any judge
  other than `claude-opus-5-5` on Claude, which is the actor's own model family, so those
  reports carry `"judge_family": "same as actor"`. Only a run that passes all of this reports
  `"evidence": "decision"`. A CL-Bench decision plays `N`, `F`, `PP` and `P`; it refuses `E`
  and `EH`, which are ablations. It runs upstream's `default` schedule at seed 42 and plays
  `run_index` 1 by default. When a decision interval contains its bound (0 for "helps" and
  "beats", -0.05 for "not worse"), the decision is incomplete and the report says that the protocol
  calls for the next ordering; the figures stay in the report. It is complete once the three
  orderings have run, or no interval holds its bound. Add an ordering with the same run id: `--seeds 1,2`, then `--seeds 1,2,3`. The orderings come in that
  order only, so `--seeds 2` alone is refused, and a finished cell is not replayed. Run index 4 is
  allowed once, as the replacement for one voided run. The report states the run indexes played.
  The decision reads `PP - N` and `PP - F`. The pairs `P - N` and `P - F` are the product gap and
  only describe.
- **panel** is the release panel. It runs from a clean checkout of the release tag `v<version>` and
  refuses any other checkout. It runs the Exomem arms on a fixed slice of development cases:
  CL-Bench `PP` and `P` on the `multi_group` variant (never the `default` schedule), the LAB dev
  matters with `WP`, and the planted dev cases with `E`. It is evidence and never a gate. If the
  actor's CLI version or reported model differs from the previous panel, the control arms (`N`,
  `F`, `S`, `P`) run too, and the `.md` names the change. The stored files hold numbers, ids and
  arm codes only.

Every report carries `"label": "internal diagnostic"`.

## Faults

A product failure is scored: a wrong answer, a refusal, a timeout, an error result that the CLI
returns (a spent turn or context budget included) or a missing deliverable. An unanswered planted
case scores as `stale_trusted` and not `correct`. A LAB matter with no deliverable scores 0. A
harness fault is the harness failing to run the product. The evidence is a CLI crash or a CLI that
sends no `init` event before its timeout, an Exomem MCP server that is not `connected`, a lost
transcript, a reported model other than the requested one, a credential source other than
the one the run declared (see Billing), or an account limit that the CLI reports as rejected. Every session's `init` event is
checked.

1. The run retries a session with a harness fault, with the same inputs, at most twice. In
   CL-Bench only a question's first turn is retried, because upstream cannot rewind a question.
2. In CL-Bench, a fault that survives voids the whole run index for every arm. The run skips the
   voided index's remaining cells.
3. In LAB and planted, a fault that survives strikes the matter or case from every arm.
4. A rejected limit belongs to the account — a subscription `rate_limit_event` whose status is
   `rejected`, or a `billing_error` for a credit balance that cannot pay — so it stops the whole
   run at once, with
   no retry and no further cell, matter or session. The command prints one line that says the run
   waits for room, and scores no loss. Exhausted credits require funding before resuming; they have no reset time.
   With `--jobs` above 1, a session already running ends when
   it meets the same rejection. The unit that hit the limit has no result, so the run is
   incomplete (rule 6).
5. A held-out report says the decision is void after a second voided CL-Bench run, or after more
   than 2 struck units.
6. A held-out report says the decision is incomplete, and decides nothing, while a judgement has
   failed, a unit is missing or a scheduled CL-Bench cell has not finished. It names each one.
   A CL-Bench decision is also incomplete while a decision interval holds its bound and an ordering
   is left to play. It names the next ordering; add it with `--seeds`.
   For the other causes, run the same command again, with the same run id. The judge retries failed items. A resume
   must match the run it continues: `outcome.json` records the product revision, whether the
   checkout had changes, and the CLI version (`claude --version`). A call that differs in any of
   them refuses before it starts a session. Use a new run id, or restore the checkout and CLI.
   - CL-Bench: a finished cell is not replayed. A cell that never reached its evaluation replays
     from its first question, and the run keeps the old one under `unfinished/`. The report's
     `runs.replayed` lists each replayed cell, how many times it replayed and its parked folders.
   - Planted: the run answers only the cases that have no answer file. Each arm's
     `manifest.json` is written once, and a resume must match it.
   - LAB: the run plays only the matters that lack a `result.json` for a requested arm. A matter
     that stopped half way replays every arm, because a copying arm starts from its source's
     snapshot, and the run keeps the old matter under `unfinished/`. The same run id must repeat
     the tasks, arms, model, effort, product revision, checkout state and CLI of the first call.
     The report's `runs.replayed` lists each replayed matter (its folder name), the run it belongs
     to, how many times it replayed and its parked folders.

Every report lists each arm's scheduled, valid, invalid and missing units.

## Commands

Run them from the repository root with `PYTHONPATH=benchmarks:src`, as `python -m membench.cli`.

1. Fetch the upstreams once: `membench outcome fetch`. It clones each pinned commit, syncs its
   environment, downloads the CL-Bench databases and prints their digests. A second run changes
   nothing. A checkout at another commit is refused, and the message gives the fix.
2. Run a suite: `membench outcome run clbench --run-id r1`. Add `--arms E,F`, `--seeds 1,2`,
   `--jobs 2`, `--model`, `--effort` or `--limit 3` as needed. `--limit` plays the first N
   questions, matters or cases and is for dev runs only.
3. Report it: `membench outcome report clbench --run-id r1`. LAB and planted also judge, with
   `--judge claude` (default) or `--judge codex`. The judge model id is recorded in the report.
   Add `--rejudge-sample codex` to LAB or planted to re-judge a seeded random 20% of the items
   with `gpt-6.1-sol`. It writes its own files (`judge-codex-sample/`) and adds a `rejudge_sample`
   block with the agreement to the report. The block is description only and never changes a
   decision. The command writes the report first and the sample after it, and refuses the report's
   own judge backend. It spends Codex quota, so run it only when Codex has room.
4. The product under test is this checkout. Each arm manifest records `exomem --version`, the
   checkout's commit, the CLI version, the requested and reported model, the tools served and the
   MCP config digest.
5. Check out the release tag `vX.Y.Z` in a clean worktree. Then run the release panel there:
   `membench outcome panel --run-id p1 --version X.Y.Z`. Add `--controls` to run the control arms
   without an actor change.
6. Run a decision: `membench outcome run lab --split heldout --run-id h1`.

A run spends subscription quota or API credits. State the cost before starting one.
Optionally add `--estimated-cost-usd 2.50` to record your estimate in `outcome.json` and print it before actors launch.
The value must be finite and nonnegative. It is an owner estimate, not an automatic calculation or approval gate.
A resume keeps the estimate unless you supply a replacement. The run's billing declaration remains unchanged.

## Billing

A session is billed to a subscription login or to API credits. It is the same model either way,
so the source is a run condition to record, not a defect. A run declares its source with
`EVERMATTER_OUTCOME_BILLING` (`subscription`, the default, or `credits`). The declaration decides the
environment of every actor and judge session. Under `subscription`, sessions receive no
`ANTHROPIC_API_KEY`, even when the shell holds one. Under `credits`, the default credential
transport requires the shell's Console key before the first session.

Set `EVERMATTER_OUTCOME_CREDIT_AUTH=launcher` only when a managed launcher supplies the credit key
inside its child process. The runner then drops any inherited key and permits a parent environment
without one. The billing declaration stays `credits`, and each session must still report
`apiKeySource=ANTHROPIC_API_KEY`. The launcher owns account selection, key retrieval and its spending
ledger. An unset credential transport, or `environment`, keeps the existing environment-key path. The incidents runner
plays a one-turn session through `harness claude-credits run --stream-json` under this transport. Set
`EVERMATTER_OUTCOME_CREDIT_BUDGET` to each session's cap in USD; `EVERMATTER_OUTCOME_CREDIT_ACCOUNT` defaults to `auto`.
An unknown transport refuses before the first session.

- Faults. A session whose `init` event reports another `apiKeySource` than the declared one (`none` for
  `subscription`, `ANTHROPIC_API_KEY` for `credits`) is a harness fault. A source outside that
  closed set is a fault too. One run never mixes sources by accident.
- Evidence. A credit run may read as decision evidence once the sequence-11 billing amendment is
  acknowledged. Until then decision runs stay on the subscription as the preregistration
  registers: a held-out run declared on credits, or judged on credits, reads as instrument
  evidence.
- Records. `outcome.json`, the incidents manifest and the f33 manifest store the declared source. Each
  arm manifest stores the reported `api_key_source` and its `billing` name beside the model. A session
  with no recorded source reads `unknown`.
- Reports. Every report opens with one `billing:` line that sets the declared source against the
  sources the run's sessions reported. It says plainly when they differ or one is unknown. The
  panel also says when it ran on other sources than the previous panel.
- The claude judge's billing is declared, not observed: its result names no credential source.
  `judge.json` records the declaration, and a judging directory keeps one source. A `judge.json`
  from before the field resumes and re-reports unchanged: its billing reads `subscription`, marked
  `billing_inferred`, because the run followed the protocol that put decision judges on the
  subscription although the judge's own environment was never checked. The report says so in a
  `judge billing:` line. A Codex judge gets no `ANTHROPIC_API_KEY`.

# Proposal

## Why

A script on the owner's machine checks the owner's commitments on a schedule, for example every 30 minutes with a
20-second timeout. It reminds the owner of follow-ups that nobody brought up. It needs the whole agenda in one
answer, read through the running service. It must not open the vault from its own process.

No current path gives that answer:

- `evermatter <command> --json --authorization-session-fd` runs the command in the CLI's own process. The
  descriptor only carries a bearer that the CLI checks against the vault in that process. The running service
  never sees the call.
- `query_plan_items` reads one collection per call. Records would need `query_records` plus a second copy of the
  agenda's date rules in the script.
- The recall agenda block is a summary for a model's context, not a census:
  - its rows are capped at twelve, and ended windows give three titles;
  - its id changes on every edit;
  - it drops open plan items with no date;
  - it has no collection id, row kind, state class, triage values, owner, deferral or last-change age;
  - it names a plan area, which has no status, as an unchecked status.
- No collection can say which field holds a row's owner or its deferral, so a reminder cannot say who acts or
  until when the owner put it off.
- No Planning value tells agreed work from a candidate. `commitment` and `horizon` values carry no attributes.

## What Changes

- **A lean CLI subcommand.** `evermatter agenda` finds the local listener, posts to `/api/read_agenda` and prints
  one JSON object.
  - With a token file set, it sends that local token. Without one, it mints its own local owner session, which
    expires shortly after the call's deadline. It uses that session for the one request, then revokes and deletes it. The
    token never reaches disk or output.
  - It is dispatched before any vault binding. It imports neither the command registry nor the vault code.
  - It works under one deadline from its start, 18 seconds by default. `--deadline` can lower it.
  - It exits 0 whenever the service answers with success, a partial answer included. It exits 1 only when the
    service is unreachable, refuses the caller, the deadline passes, it cannot mint its own session, or the request
    fails unexpectedly. Every exit 1 prints one JSON error envelope, never a traceback.
- **A REST-only census command.** `read_agenda` returns every agenda row of the owner's store collections in one
  reply. It is on REST only, listed as a service command, and only the owner can run it. It is not on MCP or the
  registry CLI.
- **One reply, capped.** The census adds the part `open` for open plan items that no dated part holds. A reply
  holds at most 2,000 rows. Past the cap it says `complete: false` with reason `truncated`. Its counts per part
  stay exact.
- **A read sized for the cap.** The census reads under its own query profile, which allows more time than the
  Records profile. It counts every part first, then reads the parts in the agenda's order until the cap. The cut
  falls in the part where the cap is reached: every earlier part is served whole, and later parts are only
  counted. If its time or cost limit still runs out, it serves what it read with exact counts and names the rest.
- **Stable rows.** Each row carries a stable id that survives edits, the versioned id for edit tools, its row
  kind, collection, state and state class, its dates, its owner, its deferral and its last-change age. A plan row
  also carries its `commitment` and `horizon` values with their registry attributes.
- **A coverage block.** The reply names what it served and how: each Records collection's served window, each
  plan's rows with no delivery state, each plan with no dates, each collection with no owner or deferral role,
  and each collection whose stored follow-up declaration is invalid. None of these makes the reply incomplete.
- **A follow-up declaration.** A collection manifest may declare
  `follow_up: {owner, deferred_until, deferral_note}`, naming its own fields. Create and revise refuse an invalid
  declaration. A stored invalid declaration stays readable: its rows are served with no owner values, and the
  census names it.
- **An `agreed` attribute.** The shipped Planning values give each `commitment` value the boolean `agreed`:
  true for `committed`, false for `uncommitted` and `considering`. A vault commitment value can set it to mark
  agreed work. The census passes it through, and nothing else reads it. Planning validation does not change.
- **One reading.** `agenda.read` takes a row cap, a switch for the open rest and a switch to read in slices, one
  part of one collection at a time, so recall and the census share the part rules. Recall keeps its caps and its
  read.
- **Honest-value repairs in the shared reading.**
  - The census tells "no file collections" from "file collections not checked". Recall still cannot tell, and
    keeps its sentence.
  - It lists every status that has no readable class, with its collection. Before, it kept eight names and lost
    the collections.
  - A row with no status, such as a plan area, is counted as a row with no delivery state. Recall no longer
    names it as an unchecked status.

## Capabilities

### New Capabilities

- `agenda-census`: the `read_agenda` reply, its rows, cap, coverage and owner gate.

### Modified Capabilities

- `structured-collections`: the `follow_up` declaration.
- `command-surface`: the lean `agenda` subcommand.
- `planning`: the `agreed` attribute on commitment values.

## Impact

- Code: the CLI entry, the local listener helper, the session authority and its settings, the command registry and credential matrix, the query
  runtime's profiles, the agenda reading, the manifest validator with its JSON schema and authoring hints, the
  Planning values registry, the generated capability document and the skill scaffold's
  manifest reference.
- The change adds one REST command and one CLI subcommand, and no MCP tool. It adds no store table and no
  migration.
- Recall's agenda block keeps its rows, caps and reserve. Its unchecked statuses no longer include rows with no
  status.
- A `follow_up` declaration that a manifest already carries stays readable. Its next create or revise is
  validated.
- Existing plans gain a `follow_up` declaration only through an ordinary schema revise, one collection at a time.
  The revise rewrites no row.
- Rollback: revert the release. The change writes no new stored state in the vault or the store, so no store
  restore is needed. The command's own sessions are access sessions, which the previous release reads.
- The consumer reads the census through `data` in the success envelope.
- Deferred: serving Records rows whose dates passed while they stay open. The census names each Records
  collection's served window instead. The limit is the read: those rows can be found only by a seek over every
  past-dated row of a collection, which has no bound and grows every day. Serving them needs a bound and would
  modify the agenda requirement of the active change `carry-dated-agenda-in-recall`, so that decision belongs to
  the agenda's owner.

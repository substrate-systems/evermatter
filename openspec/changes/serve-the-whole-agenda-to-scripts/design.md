# Design

## Context

The active change `carry-dated-agenda-in-recall` gave recall an `agenda` block. That block reads the store's
`item_dates` index and the per-collection `item_date_state` rows. It sorts each row into one part: today,
waiting, overdue, the next seven days, or ended but still open. The block is a capped summary for a model's
context. A scheduled script needs the whole set of rows, with ids that survive edits, through the running
service. See proposal.md for the gaps.

Every code fact below was checked by running code in a worktree with temporary state, unless it says it was
read from the code.
Measured times are stated as outcomes only.

## Goals / Non-Goals

Goals:
- One call returns the whole agenda of the owner's store collections, read once, through the running service.
- The CLI process never binds or opens a vault.
- Each row names who acts and until when the owner put it off, where the collection declares it.
- The reply says what it could not check. An unknown is never an empty list, a zero or a missing key.
- Recall and the census share one reading of the part rules.

Non-goals:
- No reminder, notification or scheduling in Evermatter. The script decides what to send.
- No MCP tool, and no registry CLI route for the census.
- No paging. One reply holds the census up to its cap.
- No Records rows whose dates passed while they stay open (see Risks).
- No rows from collections kept in files. The census names them as unchecked.

## Decisions

### Transport: a lean CLI subcommand

Checked facts:
- Read from the code: `__main__._main` dispatches its lean commands (`cell-backup` and the other cell jobs) at
  its top. That is before `runtime_resources.bootstrap()` and before `_dispatch_main` binds `--vault` or
  `EVERMATTER_VAULT_PATH`. The lean commands then go through `_run_command`, which imports
  `vault_store.cli_fence`.
- The bundled hook module `evermatter._hooks.evermatter_local_credentials` imports only the standard library.
  It loads from the package as well as from the hook's own folder. Its `local_lane()` reads the token from
  `EVERMATTER_LOCAL_TOKEN_FILE` and the port from `EVERMATTER_LOCAL_PORT`, else from the service's
  `service.env`. Its `Lane.post` uses no proxy and follows no redirect. It drops the body of an HTTP error.
- A prototype of this subcommand's path loaded the entry module and the hook module, then posted to a real
  loopback listener. An import trace of its start-up showed no module of `commands`, `command_surface`, `vault`,
  `layout`, `vault_store`, `collection_store`, `server_rest`, `runtime_resources`, `query_engine`, `agenda` or
  `governance`.
- The prototype ran with `EVERMATTER_VAULT_PATH` set to a missing path, then to an empty folder. An audit hook
  recorded no open, listing, creation, rename or removal under either path. The missing path stayed missing,
  and the empty folder stayed empty with its modification time unchanged.
- Read from the code: the REST facade answers an error with the shared error envelope and an HTTP status from
  `cli_ops.http_status_for`, 400 by default.

Decisions:
- `evermatter agenda` is a subcommand of the entry module, outside the command registry. `_main` dispatches it
  first, ahead of the lean commands, because `_run_command` imports vault code.
- Its code lives in a new module, `evermatter/agenda_client.py`. That module imports the standard library and the
  hook module. Its one job: find the listener, post `{}` to `/api/read_agenda`, print one JSON object. With no
  token file, it also loads `agenda_session`, which imports the session settings and store, and no vault code
  (see "The command's own session").
- The listener comes from the hook module's one lookup, so the CLI and the hooks share the `service.env` port
  fallback. The subcommand takes no token or port flags.
- That lookup gains the cause of a miss: no token file set, an unreadable token file, an empty token, or no port.
  Read from the code: today `local_credential()` returns `("", None)` for each of them. `local_lane()` keeps its
  return value, so the hooks do not change. The CLI names the cause in its error. There is no second copy.
- The CLI sends the lane's request through its own opener, which keeps an error answer's body, so it can print
  the service's envelope. The opener uses no proxy and the hook module's no-redirect handler. `Lane.post` does not
  change: the hook module ships into every hook folder and the plugin, so it changes only in its lookup.
- One deadline governs the call. The clock starts at the entry module's first statement, the earliest code the
  package controls. The default is 18 seconds. `--deadline SECONDS` may lower it and refuses a higher value.
- The CLI sends the request on a daemon thread and waits for it until the deadline. Past the deadline it answers
  and exits, and leaves the thread behind. The listener lookup, which reads the token file and, with no exported
  port, `service.env`, waits the same way, and so does its own session's setup. The code lives in
  `agenda_client.py`, not in the hook module.
- Checked on a loopback listener that sent its answer one byte at a time: with one fixed timeout, `urlopen` read
  the whole answer long after the deadline, because that timeout bounds each socket operation, not the
  exchange. With the request on a thread joined with the time left, the call ended at the deadline whether the
  headers or the body came slowly, or no answer came. So the deadline bounds the exchange.
- Rejected: setting the socket's timeout to the time left before each read. `http.client` reads through a file
  object over the socket, so that needs a socket wrapper that relies on private socket internals.
- The interpreter's own start-up runs before that clock. The default leaves two seconds of a 20-second scheduler
  budget for it.
- Exit codes and output:
  - 0 with the service's success envelope, `complete: false` answers included;
  - 1 with `{success: false, error: {code: "LOCAL_SERVICE_UNREACHABLE"}}` and the lookup's cause when there is
    no usable token or port, or when the connection fails or the service answers neither success nor a refusal;
  - 1 with `LOCAL_SESSION_UNAVAILABLE` and the token-file remedy when no token file is set and the command cannot
    open its own session (the session settings are missing or unreadable, or the session store fails);
  - 1 with `LOCAL_SERVICE_REFUSED` when the listener answers HTTP 401 or 403. A 401 refuses the bearer. When
    that bearer is the command's own session, the cause is `session_settings_differ`: the command and the running
    service read different session settings, because the environment overrides `service.env`, the service
    started before `service.env` changed, or the command runs as another user, whose session store defaults to its
    own folder. The message names those three fixes and no token file. The local door
    sends a 403 only for its own ingress check (host, origin, transit or stamp), before it reads any bearer, so
    that message names the door's refusal and neither a token nor the session settings;
  - 1 with the service's own envelope when it refuses the caller (`AGENDA_OWNER_ONLY`,
    `AGENDA_BOUNDARY_UNREADABLE`);
  - 1 with `AGENDA_DEADLINE_PASSED` when the deadline passes before the listener's settings, the command's own
    session or the answer is read;
  - 1 with `AGENDA_READ_FAILED` when the request fails in any other way;
  - 2 for a usage error.

Timing, checked on a loaded host with a large seeded store, over a prototype route on a real loopback listener:
CLI start-up alone, the server read and the whole call from process start to exit each finished inside the
default deadline with room.

Rejected:
- A registry attribute that routes a registry command's CLI call to the service. The registry CLI binds the
  vault before any command runs, so its import cost and its vault binding would stay.
- Running the census in the CLI process with a vault path. The script must not open the vault from its own
  process, and a second process would race the service's writer.

The nearest published guidance is "Writing effective tools for agents", for its rule that a tool is one obvious
operation. No roster row fits a deterministic service read for a script more closely.

### The command's own session

A script may run `evermatter agenda` unattended and repeatedly. A token file is a setup step, and the session it
holds, issued by `evermatter auth issue-local`, never expires. So when `EVERMATTER_LOCAL_TOKEN_FILE` is not set, the
command opens its own session for its one request. That session ends with the call.

The mint reads the service's signing key, `EVERMATTER_JWT_SIGNING_KEY`, from the environment or `service.env`. That
key can forge any owner session. So the own session suits a script that runs as the service's user, which can
already read `service.env`: there it adds no exposure. A script under another user or in a sandbox keeps a token
file, because one revocable owner session is the narrower credential. Never give such a script the signing key.

Checked facts:
- Read from the code: a durable session (schema 1, what `evermatter auth issue-local` writes) cannot carry an
  expiry. `SessionRecord.structurally_valid` refuses one with `expires_at` set, so a stored one would read as
  corrupt, and `evermatter auth sessions` of the previous release would fail on it.
- Read from the code: an access session (schema 2) carries `expires_at` and a refresh family. The session
  authority refuses it once the clock reaches `expires_at`, in `_validate_record_authoritatively` and in the
  stale-cache check. The local door's verifier calls that same `validate`, so every release that reads access
  sessions refuses an expired one at the local listener. No change to the check was needed.
- Checked: importing `server_auth` loads the vault, layout and governance modules. The settings that the local
  authority needs, and the local issuer, audience and scopes, read nothing of them.

Decisions:
- The command mints the session in process, through the local session authority that `evermatter auth
  issue-local` uses, with no subprocess. The session settings and the local door's constants move into a lean
  module, `session_settings`. `server_auth`, `local_ingress` and `issue-local` read them from there, so each
  stays in one place.
- The session is an access session with a refresh family of its own (`SessionAuthority.issue_expiring`). Its
  client label is `agenda-read`. The session and its family expire together, 15 seconds after the call's
  deadline, so no active record without an expiry exists at any step. No refresh token is handed out.
  - The family's expiry is a new optional field. Every other family keeps its stored shape and stays without an
    expiry. An expired family is inactive, so validation, refresh and issuance refuse it.
- Before it writes either record, `issue_expiring` adds an entry to an expiring-session ledger, a collection of
  its own keyed by a tag of the client, the expiry and the session id. Whatever a mint cut short or a killed run leaves is therefore findable
  without listing the sessions collection.
- The command sends the session's token with its one request. Then, whatever the request's outcome, it cleans up:
  1. It revokes the session (`tombstone`, which ends the family too).
  2. It deletes the session's record, its family's record and its ledger entry (`delete_expiring`).
  3. It removes up to three ended `agenda-read` sessions that earlier runs left (`sweep_expiring`).
- Without the deletes, each call would leave its records for good, and `evermatter auth sessions` and
  `revoke --all`, which read every record, would grow with use. Each removal checks every record before it
  deletes one: the session must be an `agenda-read` access session and the family an `agenda-read` family, each
  revoked or expired. A record of another client is left alone. The ledger entry goes last, so a removal cut
  short is finished by a later sweep.
- The sweep lists only the ledger, which holds the sessions not yet removed. It picks `agenda-read`'s ended
  entries by their keys, so another client's entries cannot use up its limit, and reads at most three readable
  ones, oldest first. It skips an unreadable entry, or an entry whose session or family record cannot be read:
  undecryptable, unparsable or stored under another id. So one bad value cannot stop every later sweep. Such
  values come from corruption, not from a change of signing key, which starts a new ledger, since the
  collections' names derive from the key. Apart from them, its cost stays constant: each call adds one entry and removes its own, plus up to three left by earlier
  runs, so the ledger shrinks after any run of kills.
  - The session store had no cleanup of ended sessions to reuse, and its storage had no delete. The local file
    backend gains one that also removes the record's lock file; the remote store already has one.
  - A sweep that lists every session was rejected: its cost grows with the store.
- A cleanup that fails leaves the outcome as it is and adds `diagnostics.local_session`:
  `LOCAL_SESSION_NOT_REVOKED` with the session id, its expiry and the command that ends it now;
  `LOCAL_SESSION_NOT_REMOVED` when the session was revoked but its record stays; or
  `LOCAL_SESSION_SWEEP_FAILED` when only the sweep failed. A later call removes what stays. When the sweep
  skipped unreadable entries or records, the diagnostics carry `skipped_ledger_entries` with their count, under
  `LOCAL_SESSION_LEDGER_UNREADABLE` when nothing else failed.
- The token stays in the process. It is never written to disk or printed. A run killed mid-call leaves a session
  that expires within about half a minute, and a later call removes it.
- The command reads the session settings as the service does: each setting from its environment, else from the
  service's `service.env`, as it already finds the port.
- It imports the session settings and the session store, and no vault, layout, governance, registry or query
  code. The session store holds sessions, not notes, so the command still opens nothing under the vault.
- A mint that fails answers `LOCAL_SESSION_UNAVAILABLE` with cause `session_settings` or `session_store`, never a
  traceback. Its message names what failed, then leads its remedy with the token file: set
  `EVERMATTER_LOCAL_TOKEN_FILE`, or run the command as the service's user. A user that cannot read `service.env`
  gets the same answer. No message suggests handing the caller the signing key or loosening the file's
  permissions.
- A set token file keeps the earlier behaviour: the command sends that token and mints nothing.
- The whole call stays within its deadline while the session store answers (see Debt). The command keeps the last second of it, or a quarter of a shorter
  deadline, for the cleanup. Setup, mint and request share what comes before, and the cleanup gets what remains.
  - The setup reads `service.env`, imports the session modules, builds the authority and then looks up the
    listener's port, which may also come from `service.env`. It runs on a daemon thread, so a settings file on a
    hung mount cannot hold the call: at the deadline the command answers `AGENDA_DEADLINE_PASSED`, saying that
    it sent no request. Any other setup error answers `AGENDA_READ_FAILED` with the error's type.
  - A cleanup cut short at the deadline leaves a session that expires by itself, and a later call removes it.
- Any other error during the request ends as one `AGENDA_READ_FAILED` envelope, after the cleanup. Its message
  names the error's type only, since an exception's text may carry the request.

Rejected:
- A scoped standing token: it never expires, and it needs a scope system that the local door does not have.
- A mint by the caller for each pass: a process per pass is slow, and a killed pass leaks a session that never
  expires.

### The command

- Name `read_agenda`, surfaces `rest` only, `product_surface="service"`, no inputs.
  - Checked: no command is on REST alone today. A command built with surfaces `{rest}` and the `service`
    surface was accepted, and its `agent_listed` was false.
- Owner gate:
  - Checked: `_OWNER_ONLY_COMMANDS` gives the rule `non_authorizing`, and enforcing it on a guest principal
    returned the guest unchanged. The set classifies the route and does not refuse.
  - Checked: a command left out of every class raised `AuthorizationRouteUnclassified`, so the new command
    must join the set or start-up fails.
  - So `read_agenda` joins `_OWNER_ONLY_COMMANDS`. Its leaf refuses, before it opens the store:
    - a caller that is not the owner with unrestricted access, connector ceilings included, with
      `AGENDA_OWNER_ONLY`, as `face_search.require_owner` refuses faces;
    - an access boundary that cannot be read, with `AGENDA_BOUNDARY_UNREADABLE`, because the gate cannot tell
      whether the caller is unrestricted.
  - The leaf and recall's block call one gate, `agenda.withheld`. Each maps its outcome to its own answer.
  - The dispatcher refuses an unreadable boundary before its disclosure boundary opens. Checked: with that
    refusal only in the leaf, the boundary's receipt read the access boundary again and answered
    `BoundaryUnavailable` in its place. The refusal reads the access boundary but no content, and takes no input, so it needs no receipt.
    The other refusals stay in the leaf, where every registered read takes its store snapshot.
- Release: the reply holds rows of the owner's collections, so `read_agenda` is a content command. It is a leaf
  of the command registry, as `record_memory` is, with the `structure` projector and receipt outcome. It never
  joins the metadata-only list.
- The local token gives the `owner-local` principal, which is the owner.

### The read session

- The census reads in one `runtime.read_session` with a new `census` profile. Recall keeps `records`.
- Checked, from `runtime.QueryLimits`: `records` allows 1,000 ms of the request thread's CPU, 100,000 row
  visits, 64 MiB of temporary bytes, 1,000 groups and 8 MiB of state. Read from the code: `Deadline` sets the
  wall bound to the larger of the CPU bound and 2,000 ms, cut to what remains of the request's budget.
- `records` is too small. On a large seeded store, a read at the cap can pass the `records` wall bound and
  answer `QUERY_TIMEOUT`, most of all as the first read in a new process.
- The `census` profile copies `records` and sets the CPU bound to 5,000 ms. The wall bound is then 5,000 ms too.
  The bound was sized on an earlier prototype that titled every row it read. The slice walk below was not timed;
  task 5.6's test proves what the walk does when the bound stops it.
- The profile fits the CLI. The service's share is at most 5 seconds. Timed over a real loopback listener, the
  CLI's own share stayed a small part of that. Twice their sum is less than the 18-second deadline. The MCP
  request budget, the only budget that cuts the wall bound, is 50 seconds by default.
- `census` is not a caller's choice. Read from the code: the query tools offer only the profiles in
  `query_engine.validation.PROFILES`, `interactive` and `analytics`.
- Read from the code: the runtime keeps a shared Records row allowance only for the profile named `records`.
  Under `census`, the session counts its own visits. The census admits collections for lookup, which counts
  no rows, so its visits are the rows it titles.

The census read is incremental by slice, so a timeout keeps what was titled:
- Checked on the shipped read: the statement for all plans sorts before it returns its first row. Rows get
  their ids only in `_titles`, after every statement. A deadline that passes in `_titles` raises out of `read`,
  and every row read is lost. A deadline that passes while a collection is admitted is filed as `busy`.
- So the census read works by slice; recall's read does not. The census read works in two steps:
  1. It counts each part per collection with aggregate statements, which title no row. Each count is a slice: one
     part of one collection. The `open` part joins the same grouping.
  2. It walks the parts in the agenda's order and, within a part, the collections in collection-id order. It
     titles a slice only while the remaining cap allows, and the slice at the cap only up to it. So titling never
     passes the cap plus one row. The cut falls in the part where the cap is reached: every earlier part is served
     whole, and later parts are only counted. When the dated parts hold fewer rows than the cap, that part is
     `open`: undated items, items dated beyond the seven days, and started items with no end. Within the cut part,
     slices go by collection id, not by date.
- Checked on a small seeded store: the shipped plan count statement, `SELECT part,collection_id,COUNT(*) ...
  GROUP BY part,collection_id`, gave one row per slice, and its per-part sums equalled the read's counts. A slice
  walk computed from those rows, with a cap below the total, took exactly the cap plus one row, and the cut fell
  in the last part. Read from the code: the Records count statement groups by `part,collection_id,closed`, so it
  gives the same slices once closed rows are set aside.
- When the session's deadline passes after the counts, the read stops. The census serves the slices it titled,
  names each slice not titled, by collection and part, as `session_timeout` in `unchecked`, and keeps the exact
  counts.
- `QUERY_COST_LIMIT` stops the read the same way, and names each slice not titled as `session_cost_limit`.
- A deadline that passes while a collection is admitted ends the read the same way. It is never filed as
  `busy`.
- An earlier prototype that read one collection at a time served the finished collections' rows when the bound
  was lowered; the slice walk is proven by task 5.6's test, not by that prototype.
- A stop before the counts are done reads no rows. The reply is a success with `complete: false`,
  `session_timeout` or `session_cost_limit` for the whole store, null rows, a null count for every part and null coverage.
- Other failures answer success with `complete: false`, null rows, a null count for every part and null coverage:
  - `QUERY_BUSY` gives `store_busy`;
  - a vault with no store file gives `no_store`;
  - any other store error gives `store_unavailable`.
- A collection whose date index is building is `warming`, as recall names it. Its rows are not served.

### One reading for recall and the census

Checked: `agenda.read(session, vault_root, day)` has one caller, `agenda.prepare`. Recall calls `prepare` from
`activate_context`. Tests call `prepare`, `block_for` and `Reading`, never `read`.

- `read` gains one keyword-only parameter, `census_cap`, null for recall. Recall keeps 12 live rows and 3 ended
  rows, as today. When the census passes its row cap plus one (so the reply can tell a cut from an exact fit),
  `read` also returns open plan items that no dated part holds in part `open`, counts first, then titles slices
  in the agenda's order and stops at the session's bounds (see the read session). One switch replaces three
  that only the census set, always together.
- The part SQL stays the only copy of the part rules.
- `_titles` keeps a row's end even when it equals its start. Recall's block still omits it then, so recall's
  rows do not change.

Which existing tests change:
- None of `tests/test_agenda.py` changes.
- Its two checks of the sentence "File collections, if present, were unchecked." keep passing, because recall
  still does not know and keeps that sentence.
- Its check that the unchecked statuses are `["parked"]` keeps passing, because recall's block still lists the
  distinct status names.
- New tests cover what changes in recall: an area is no longer an unchecked status, and the counts agree.

### Rows and ids

Checked on a plan row and a Records row, before and after an edit of the same row:
- The served id changed (`<head>.<version>` gave a new version part), and the part before the dot stayed the same.
- That part equals `page_ids.part_head(item_key)`.

Each census row carries:
- `id`: `<collection_id>/<part_head>`, stable across edits;
- `part_id`: the full versioned id, for edit tools;
- `title`, `row_kind` (`plan_item` or `dated_record`), `collection_id` and `collection` (its title);
- `part`, `state` and `state_class`;
- `starts`, `ends` and `due`. A date is served as stored, and an instant in the owner's zone, as recall serves
  them. `ends` carries its value even when it equals `starts`;
- `commitment` and `horizon` on plan rows, null on Records rows;
- `owner_key`, `deferral` and `last_change_age_s`.

`row_kind` is the census's own name. Planning has its own `kind` field, so the row does not reuse that name.

State:
- Checked: `item_dates.status` holds the raw stored value. A plan item saved as waiting stored `waiting`.
- `state` is that raw value. A plan row's `state_class` is the registry `class` of its status. The census serves
  only open statuses, so it is `open`.
- A Records row's `state_class` is `open` when its collection declares a state role: the census serves only rows
  whose state is not in `closed_states`. It is null when the collection declares no state role.

### Agreed work and candidates

Checked, from the shipped Planning values pack and its registry spec:
- Each status carries `class` (`open`, `done` or `dropped`), and `waiting` also carries `awaits: true`.
  `candidate`, `planned`, `active`, `blocked` and `waiting` are all `open`.
- No `commitment` or `horizon` value carries an attribute. The spec admits only `class`, `parents` and `awaits`.
  A vault entry that set an `agreed` attribute was refused with `INVALID_REGISTRY_DELTA`.
- So no registry value tells agreed work from a candidate today.

Decisions:
- The registry admits one more attribute, `agreed`, a boolean that only a `commitment` value may carry. It is
  validated and stays editable, as `awaits` is.
- The census passes `agreed` through. Nothing else reads it.
- Planning validation does not change. It keeps the value `committed` in `planning._validate_lifecycle`,
  `planning._committed` and `plan_progress.selects_item`, reported under Debt for the Planning owner.
- The shipped pack sets `agreed: true` on `commitment.committed` and `agreed: false` on `commitment.uncommitted`
  and `commitment.considering`. A vault commitment value may set it.
- Checked with a prototype of this change: `agreed` on a `horizon` value, and a non-boolean `agreed`, were
  refused with `INVALID_PLANNING_AGREED`, and the vocabulary registry tests passed.
- Checked from history: the pack has shipped `commitment.committed` since the registry began, and a vault save of
  a shipped key is refused (`PACK_ENTRY_FIXED`). So no saved vault entry can shadow the shipped `agreed`.
- A plan row carries `commitment: {value, attributes}` and `horizon: {value, attributes}`. `value` is the
  stored value. `attributes` holds the registry entry's attributes as the registry has them. It is null when the
  registry holds no entry for the value. The census passes them through. It never maps a value to a meaning.

### Last change

Checked:
- `items` is a view over `item_rows`.
- An edit moved the row's `row_version` from 1 to 2. It moved `updated_txn` to a later transaction, whose
  `txns.committed_at` is an ISO UTC instant.

So `last_change_age_s` is `as_of` minus `committed_at` of the row's `updated_txn`, in whole seconds. It is the
age since the row's last write of any kind, imports included, and the row schema says so. It is null when the
transaction has no time.
- Checked: a deferred read transaction fixes its snapshot at its first read of the store, not at `BEGIN`. A
  clock read before that lets a write commit between `as_of` and the snapshot, and its row gets an age below
  zero. So the census reads the store once, then the clock. `committed_at` and `as_of` are both whole seconds,
  so the age is never below zero.

### Follow-up declaration

Checked:
- Planning's fixed fields are `title`, `kind`, `status`, `lifecycle`, `priority`, `commitment`, `horizon` and
  `health`. None of them means the owner.
- An `owner` field cannot come from the Planning type without a data rewrite:
  - a write of an `owner` value to an existing plan was refused with `SCHEMA_UNKNOWN_FIELD`, although the type is
    extensible;
  - adding `owner` to Planning's core fields made every write to an existing plan refuse until its manifest
    declared the field;
  - a shipped Planning type declaration with `owner`, with the same version or the next, made the next collection
    create refuse with `COLLECTION_TYPE_VERSION_MISMATCH`. No type migration exists.
- A schema revise that added an optional `owner` field to an existing plan was accepted. The plan's rows kept
  their `row_version` and `updated_txn`. A write with `owner` then succeeded, and a revise that added a
  `follow_up` key was accepted.
- `dated` is refused on create and on revise: a string field named as `starts` gave `INVALID_COLLECTION_DATED`
  on create, and `closed_states` without `state` gave it on revise.
- A manifest with an unknown `follow_up` key is accepted today, because the top-level manifest schema allows
  extra keys.

Decisions:
- `follow_up` is a manifest key beside `dated`, declared per collection. The Planning type gets no default.
  Existing plans gain it through an ordinary schema revise.
  - `owner` names a field of type `string` or `enum`;
  - `deferred_until` names a date or datetime field;
  - `deferral_note` names a string field.
- `owner` is required. `deferred_until` is optional. `deferral_note` requires `deferred_until`, because a note
  with no date tells a reminder nothing about when to come back.
- A derived collection cannot declare it, as it cannot declare `dated`.
- It is parsed as `dated` is:
  - `parse_follow_up` keeps its refusal on the manifest (`follow_up_refusal`);
  - `require_valid_follow_up` refuses at the four places that call `require_valid_dated`: store create, store
    revise, file create and file revise;
  - the JSON schema and the authoring hints gain the key.
- A manifest that carries an invalid `follow_up` from before this change stays readable. Its rows are served
  with null owner values. The census names it in `coverage` with `invalid_follow_up`. Its next write refuses.
- A `link` field cannot be the owner on day one. Its value is a reference to a page, which the census would
  have to resolve; a `string` or `enum` value is served as stored.
- The census reads the declared fields at serve time, in the statement that reads each row's title. No index
  holds them, so a declaration change needs no warm-up.

Row values:
- `owner_key` is the owner field's value, or null when the row leaves it empty.
- `deferral` is `{until, words}` when the row has a `deferred_until` value, else null. `until` is the stored ISO
  date or datetime, as stored. `words` is null when the note is empty.

### The row cap

- One reply holds every row up to a cap of 2,000. There is no cursor and no store-wide pin.
- The rows keep recall's order: part, then the start, due date or end, then row id.
- Past the cap, the reply serves every row of the parts before the cut. In the part where the cut falls, it
  serves the slices of the collections in collection-id order, up to the cap. Later parts are only counted. It
  says `complete: false` and names `truncated`. Its counts stay exact for every part.
- Checked with a prototype on a seeded store past the cap: it served 2,000 rows and read the row past the cap,
  so the reply could name `truncated`.

### Coverage and `unchecked`

`complete` is true only when every row of every store collection on the agenda was read and served. Each
`unchecked` entry names what the read could not check, a reason and, where one applies, a collection:

| Reason | What was not checked |
| --- | --- |
| `warming`, `busy`, `unavailable` | that collection's rows |
| `session_timeout`, `session_cost_limit` | the rows of a slice (one part of one collection) the read did not title; the whole store when the read stopped before its counts were done |
| `file_collection` | a file collection's rows |
| `files_not_checked` | whether file collections exist (discovery failed) |
| `unclassed_status` (one entry per status and collection) | the rows in that status |
| `truncated` | the rows past the cap |
| `store_busy`, `no_store`, `store_unavailable` | the whole store |

`coverage` describes what was served and how. None of it makes `complete` false:

| Entry | What it says |
| --- | --- |
| `records_window` | per Records collection: rows dated today and the next seven days are served; past-dated rows are not |
| `no_delivery_state` | per plan: how many rows have no status, such as areas; they are not served |
| `undated` | per plan: it declares no dates, so its open items are in part `open` |
| `no_owner_role` | per collection: it declares no `follow_up`, so `owner_key` and `deferral` are null |
| `no_deferral_role` | per collection: its `follow_up` names no `deferred_until`, so `deferral` is null |
| `invalid_follow_up` | per collection: its stored `follow_up` is invalid, so `owner_key` and `deferral` are null |
| `closed_states` | per Records collection: how many rows in its window were left out as closed |

Checked: an area item stored a null status, and recall named it today as the unchecked status `(none)`.

The honest-value repairs sit in the shared reading:
- **File collections.** The reading takes the caller's answer: not checked, none, or the collections found.
  - The census asks collection discovery under the store binding. Checked on a mixed vault: discovery returned
    the store collection and two file collections. The ownership proof's entries named only the store
    collection, so the file ones are the rest.
  - Only file collections that are plans or declare `dated` count.
  - Recall passes "not checked", because the activation request path must not enumerate the vault
    (`tests/test_activation_request_path_no_sweep.py`, which passes today). Its sentence stays "File
    collections, if present, were unchecked." The census never says it when it knows the answer.
- **Unclassed statuses.** The reading keeps every status with no readable class, with its collection. The cap
  of eight goes. Recall's block still lists the distinct names and collapses long lists under its size cap.
- **Rows with no status.** A census read counts them per plan. Recall does not count them, so its read does no
  more work than before, and it no longer lists them as `(none)`.

### Reply shape

The CLI prints the shared envelope, `{success: true, data: {...}}`. The contract's top level is `data`'s:
- `as_of`: the instant of the read, ISO UTC;
- `day`: `{date, time_zone}`, with the UTC note when no zone is set;
- `complete`, `unchecked` and `coverage`;
- `counts`: one exact count per part, or null for each when the read stopped before its counts were done;
- `row_schema`: the parts in order, the row kinds, the state classes and the meaning of `last_change_age_s`;
- `rows`: the served rows, or null when the read stopped before its counts were done or the store was not read.

### Scale

The read uses only indexed statements over `item_dates`, plus one primary-key read per titled row for its
fields and transaction time. The counts title no row, and titling stops at the cap plus one row across all
collections, so the cap bounds the titled rows, the served rows and the reply. The read session's `census`
profile bounds its CPU, wall time and row visits. The file-collection check uses discovery, which reads the vault
listing again only where a directory changed. The census runs off the recall path, and the CLI loads no vault or
registry code. No scale defect is found at a call every 30 minutes.

### Vocabulary

The parts, row kinds, unchecked reasons and coverage entries are this command's own closed output names, as
recall's part names are. No vault vocabulary enters code. Owner and deferral fields come from each collection's
declaration. `agreed` is a registry attribute: the shipped pack holds its values, and the census passes them
through. C4: absent.

## Risks / Trade-offs

- **Records rows that ended while still open.** The agenda spec serves a Records row only today or in the next
  seven days. A booking whose date passed with no state change is not served. The census names each Records
  collection's window, so the consumer knows.
  - The real limit is the read. Checked: the query for a collection's open past-dated rows plans as
    `SEARCH item_dates USING INDEX item_dates_by_start (family=? AND collection_id=? AND starts_kind=? AND
    starts<?)`. The range has no lower bound, so each call visits every past-dated row of the collection. On the
    seeded store that was most of each collection's rows, and the set grows with every day that passes.
  - An index cannot narrow it by state: a Records collection declares its closed states, not its open ones.
  - Serving them needs a bound, such as a look-back window, and would modify the agenda requirement of the active
    change `carry-dated-agenda-in-recall`. The agenda's owner decides, so it is deferred.
- **File collections.** A vault that keeps plans in files gets `complete: false` until they move to the store.
  This is the honest answer: the census cannot read those rows.
- **A larger agenda than the cap.** A vault past 2,000 open rows gets `truncated` on every run until the cap
  rises. The counts stay exact, so the consumer can see by how much. The cut falls in the part where the cap is
  reached: every earlier part is served whole, and later parts are only counted. So dated rows come before
  `open`.
- **A loaded host near the cap.** The session's wall bound counts time spent waiting for the CPU. A host loaded
  past what the `census` profile allows gets the rows of the slices it titled, with the others named
  `session_timeout`. The next run retries.
- **The deadline's start.** The clock starts after the interpreter has started. A host so loaded that the
  interpreter takes more than two seconds to start can push the whole run past a 20-second scheduler limit.

## Debt (reported, not changed here)

- A session store that stops answering during the own session's mint or cleanup holds the process past the
  deadline, and nothing prints meanwhile: `wait_for` gives up, then `asyncio.run` joins the executor worker still
  blocked on the store before the command can print, and the interpreter joins it again at exit. Bounding it
  needs the session work off the main thread, the read's answer kept once it arrives, and an exit that skips both
  joins after the answer prints.
- The command's own session is the short-term answer. The long-term one is a same-user Unix socket that checks
  its peer's credentials, so a local caller needs no token at all.
- `local_transfer_client.local_listener` is a second listener lookup, without the `service.env` port fallback.
  It should move onto the hook module's helper.
- `__main__._core_op_main` picks the transport for `transfer_artifact` by its name and its `--operation` value.
- `agenda._titles` asks for each collection's admission a second time after `read` already did.
- `writer_lease.invoke_command` checks the boundary for `read_agenda` by its name, before the disclosure boundary
  opens. A command attribute for an early boundary refusal would replace the name check.
- Recall's read files a deadline that passes while a collection is admitted as `busy`, and loses every row read
  when the deadline passes in `_titles`. Recall keeps that read here; the census does not use it.
- Planning validation names shipped values in code (C4): `planning._validate_lifecycle` names `candidate`,
  `planned`, `committed`, `uncommitted`, `considering` and `inbox`, and `planning._committed` and
  `plan_progress.selects_item` name `committed`. This change does not touch them. The `agreed` attribute could
  replace the commitment half later; the Planning owner decides.

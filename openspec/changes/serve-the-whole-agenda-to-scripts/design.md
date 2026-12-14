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
  hook module only. Its one job: find the listener, post `{}` to `/api/read_agenda`, print one JSON object.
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
- Before each socket read and send, the CLI sets the socket's timeout to the time that remains. Its opener uses
  an HTTP handler whose connection does this. The code lives in `agenda_client.py`, not in the hook module.
- Checked on a loopback listener that sent its answer one byte at a time: with one fixed timeout, `urlopen` read
  the whole answer long after the deadline, because that timeout bounds each socket operation, not the
  exchange. With the timeout set before each read, the call ended at the deadline, through `http.client` and
  through `urllib` alike, whether the headers or the body came slowly. So the deadline bounds the whole call.
- The interpreter's own start-up runs before that clock. The default leaves two seconds of a 20-second scheduler
  budget for it.
- Exit codes and output:
  - 0 with the service's success envelope, `complete: false` answers included;
  - 1 with `{success: false, error: {code: "LOCAL_SERVICE_UNREACHABLE"}}` and the lookup's cause when there is
    no usable token or port, or when the connection fails or the service answers neither success nor a refusal;
  - 1 with `LOCAL_SERVICE_REFUSED` when the listener answers HTTP 401 or 403;
  - 1 with the service's own envelope when it refuses the caller (`AGENDA_OWNER_ONLY`,
    `AGENDA_BOUNDARY_UNREADABLE`);
  - 1 with `AGENDA_DEADLINE_PASSED` when the deadline passes before the answer is read;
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

- `local_transfer_client.local_listener` is a second listener lookup, without the `service.env` port fallback.
  It should move onto the hook module's helper.
- `__main__._core_op_main` picks the transport for `transfer_artifact` by its name and its `--operation` value.
- `agenda._titles` asks for each collection's admission a second time after `read` already did.
- `writer_lease.invoke_command` checks the boundary for `read_agenda` by its name, before the disclosure boundary
  opens. A command attribute for an early boundary refusal would replace the name check.
- `agenda_client._DeadlineSocket` keeps the reader's reference count through the socket's private `_io_refs` and
  `_decref_socketios`, which a later Python may change.
- Recall's read files a deadline that passes while a collection is admitted as `busy`, and loses every row read
  when the deadline passes in `_titles`. Recall keeps that read here; the census does not use it.
- Planning validation names shipped values in code (C4): `planning._validate_lifecycle` names `candidate`,
  `planned`, `committed`, `uncommitted`, `considering` and `inbox`, and `planning._committed` and
  `plan_progress.selects_item` name `committed`. This change does not touch them. The `agreed` attribute could
  replace the commitment half later; the Planning owner decides.

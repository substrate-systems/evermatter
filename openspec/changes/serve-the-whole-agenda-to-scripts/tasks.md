# Tasks

Each task names the proof that shows it done. Task 1's test is the change's acceptance proof; tasks 2 to 7 build
what it exercises.

## 1. Acceptance

- [x] 1.1 Prove the census end to end on the real service. Run the real manager `serve` with a real worker
  subprocess, as `tests/test_local_ingress_e2e.py` starts one, and a local listener from
  `bind_local_listener(0)`. Then:
  1. Seed two plans, one with `follow_up` and one area, and one dated Records collection, through the real REST
     write tools.
  2. Run the real `evermatter agenda` as a subprocess with the token file and port set, and
     `EVERMATTER_VAULT_PATH` set to a sentinel path that does not exist.
  3. Expect exit 0 and one JSON object holding every part, the owner values from `follow_up`, the commitment
     attributes, the area counted in `coverage`, and the plan without `follow_up` named in `coverage` with
     `no_owner_role`.
  4. Expect that the sentinel path still does not exist.
  5. Edit one row through REST, run the CLI again, and expect the same `id` and a new `part_id`.
  6. Put one collection's date index into its warming state, run the CLI, and expect exit 0, `complete: false`
     and `unchecked` naming that collection with `warming`.
  7. Stop the service, run the CLI, and expect exit 1 with `LOCAL_SERVICE_UNREACHABLE` in the error envelope.

  Proof: the new end-to-end test passes.

## 2. The lean CLI subcommand

- [x] 2.1 Add `evermatter/agenda_client.py`, importing only the standard library and the hook module
  `evermatter._hooks.evermatter_local_credentials` (task 2.5 adds the lean session modules for its own session). Dispatch `agenda` at the top of `__main__._main`, before the
  lean commands. Proof: a subprocess test runs the subcommand under `-X importtime` and finds no module of the
  command registry, the vault, the store or the query engine.
- [x] 2.2 Find the listener with the hook module's one lookup, and extend that lookup to return the cause of a
  miss: no token file set, an unreadable token file, an empty token, or no port. Keep `local_lane()`'s return
  value for the hooks, and add no second copy. Keep an error answer's body in the CLI's own opener, and leave
  `Lane.post` unchanged. Proof: a test with `EVERMATTER_LOCAL_PORT` unset finds the port in a temporary
  `service.env`; one test per cause shows it in the CLI's `LOCAL_SERVICE_UNREACHABLE` error; the hook tests pass
  unchanged.
- [x] 2.3 Take the clock at the entry module's first statement. Default the deadline to 18 seconds, let
  `--deadline` lower it, and refuse a higher value. Send the request on a daemon thread joined with the time that
  remains, in `agenda_client.py`. Proof: a listener that never answers, and one that
  sends its headers or its body a byte at a time past the deadline, each give exit 1 with
  `AGENDA_DEADLINE_PASSED` by the deadline; the trickle tests fail with one fixed timeout.
- [x] 2.4 Map the outcomes to exit codes: 0 for a success envelope; 1 for `LOCAL_SERVICE_UNREACHABLE`,
  `LOCAL_SERVICE_REFUSED`, the service's refusal envelope, `AGENDA_DEADLINE_PASSED` or `AGENDA_READ_FAILED`; 2 for a
  usage error.
  Proof: one test per outcome, through a listener that answers as the case needs.

- [x] 2.5 When no token file is set, mint the command's own local owner session in process, labelled
  `agenda-read` and expiring 15 seconds after the deadline; send it with the one request; revoke it in a
  `finally`, and report a failed revoke in `diagnostics.local_session`. Add `SessionAuthority.issue_expiring`, an
  access session with its own refresh family. Move the session settings, the owner identity and the local door's
  constants into the lean `session_settings`, and read them from the environment, else `service.env`. Proof: the
  `tests/test_agenda_client.py` tests show the minted session at the local door, its expiry, its revoke after
  the answer and after a raised request, a failed revoke kept as diagnostics, and both mint failures named; the
  import trace of the mint path loads no vault, registry, store or query module.
- [x] 2.6 Confirm the local door refuses an expired session. Proof: a test shows `LocalCredentialVerifier`
  accepts the command's session before its expiry and refuses it at the expiry.
- [x] 2.7 Document the own session in `docs/deployment.md` and the subcommand's `--help`, and add a user note.
- [x] 2.8 After the revoke, delete the session's record and its family's record with
  `SessionAuthority.delete_expiring`, which refuses any record that is not a revoked or expired `agenda-read`
  access session; give the local file backend a delete. Proof:
  `test_repeated_calls_leave_the_session_store_the_same_size` shows repeated calls leave the store's files
  unchanged and keep the sessions the command did not mint.
- [x] 2.9 Give the family the session's expiry, write an expiring-session ledger entry before either record, and
  sweep up to three ended `agenda-read` sessions per call (`sweep_expiring`). Proof:
  `test_a_later_call_removes_what_a_killed_run_left`.
- [x] 2.10 Keep the whole call within its deadline, while the session store answers (design, Debt): run the setup on a daemon thread by the deadline less the
  cleanup reserve, and bound the cleanup by the deadline. Answer any other request error with
  `AGENDA_READ_FAILED` after the cleanup. Proof: `test_a_stuck_setup_answers_by_the_deadline` and
  `test_an_unexpected_read_error_answers_one_envelope_after_the_cleanup`.

## 3. The command and its gate

- [x] 3.1 Register `read_agenda` on `rest` only, with `product_surface="service"` and no inputs. Proof: the
  surface tests show it on REST, not on MCP or the CLI, and not listed for agents.
- [x] 3.2 Add `read_agenda` to `_OWNER_ONLY_COMMANDS`. In the leaf, before the store opens, refuse a caller that
  is not the owner with unrestricted access with `AGENDA_OWNER_ONLY`, and an unreadable boundary with
  `AGENDA_BOUNDARY_UNREADABLE`, through the gate that recall's block uses (`agenda.withheld`). Register the
  command as a content leaf with the `structure` projector and receipt outcome. Proof: the credential and
  egress registry checks pass; a guest and an owner behind a connector ceiling get `AGENDA_OWNER_ONLY`; an
  unreadable boundary gets its own code; the local token is admitted.
- [x] 3.3 Regenerate `docs/capabilities.md` with `scripts/generate-capabilities.py`, and any surface fingerprint
  that a new REST command moves, through its own generator. Proof: each generator's `--check` passes.

## 4. One reading of the agenda

- [x] 4.1 Give `agenda.read` a `cap` and an `open_rest` switch (since folded into `census_cap`), with recall's caps as the defaults. Add part
  `open` for open plan items that no dated part holds. Keep a row's end when it equals its start, and omit it in
  recall's block only. Proof: `tests/test_agenda.py` passes unchanged, and a new test shows an undated open item
  in `open` only when the switch is on.
- [x] 4.2 Keep every status with no readable class, with its collection, and remove the cap of eight. Count rows
  with no status per plan, in the census read only, instead of naming `(none)`. Proof: a test with two plans
  that each hold an unclassed status shows both statuses with their plans; a test with an area shows recall no
  longer names `(none)`.
- [x] 4.3 Let the caller pass the file-collection answer: not checked, none, or the collections found. Recall
  passes "not checked" and keeps its sentence. The census asks discovery under the store binding and drops the
  collections that the ownership proof names. Proof: a test on a mixed vault names the file plan, a store-only
  vault names none, and `tests/test_activation_request_path_no_sweep.py` still passes.
- [x] 4.4 Prove that recall and the census agree. Proof: on one store and one fixed instant, each of recall's
  counts equals the census count of that part, with more than twelve rows for today.

## 5. The census reply

- [x] 5.1 Build the reply: `as_of`, `day`, `complete`, `unchecked`, `coverage`, `counts`, `row_schema` and
  `rows`. Each row has `id`, `part_id`, `row_kind`, `collection_id`, `collection`, `part`, `state`,
  `state_class`, the dates, `commitment`, `horizon`, `owner_key`, `deferral` and `last_change_age_s`. Proof: a
  test on a fixed store checks each field, `state_class: null` for a Records collection with no state role, and
  that an unknown is null.
- [x] 5.2 Read `last_change_age_s` from the row's `updated_txn` and `txns.committed_at`, in the statement that
  reads the row's title, and describe it in `row_schema` as the age since the last write of any kind. Read
  `as_of` after the snapshot is fixed. Proof: a test with a fixed clock shows the age after an edit and after a
  bulk import; a write that commits during the census gives no age below zero.
- [x] 5.3 Serve at most 2,000 rows in the agenda's order. Read one row past the cap to tell a cut from an exact
  fit, and name `truncated` with exact counts. Proof: tests with 2,000 and 2,001 qualifying rows.
- [x] 5.4 Name each Records collection's served window, the per-plan rows with no delivery state, and closed
  rows in `coverage`. Proof: a test with a past-dated open booking shows it unserved and the window named.
- [x] 5.5 Add the `census` profile to `query_engine.runtime.PROFILES`: the `records` bounds with a CPU bound of
  5,000 ms. Do not add it to `query_engine.validation.PROFILES`. Proof: the 5.6 and 5.7 tests show what the
  census does when its session stops, and a query tool refuses `execution_profile: census`.
- [x] 5.6 Add `by_slice` (since folded into `census_cap`) to `agenda.read`: count each part per collection with aggregate statements first, then
  walk the parts in the agenda's order and, within a part, the collections in collection-id order, titling each
  slice only while the cap plus one row allows. When the deadline passes, in a statement or while a collection is
  admitted, or `QUERY_COST_LIMIT` stops the read, keep the titled slices and the counts, and return the others
  as not titled. Proof: on a store past the cap whose dated rows fit under it, at most 2,001 rows are titled,
  every dated row is served, the cut falls in `open` and the counts are exact; with the session bound lowered so
  the deadline passes in part `open`, the dated rows are served with ids, each untitled slice is named
  `session_timeout`, no collection is named `busy` and the counts are exact; a lowered visit bound gives
  `session_cost_limit` the same way.
- [x] 5.7 Turn a stop before the counts are done, `QUERY_BUSY`, a missing store and other store errors into a
  success with `complete: false`, null rows, a null count for every part, null coverage and the named reason. Proof: one test per
  reason, with the session bound lowered for the timeout.

## 6. Follow-up declaration and agreed work

- [x] 6.1 Add `follow_up` beside `dated`: the parse with its kept refusal, the check at the four create and
  revise call sites, the JSON schema key and the authoring hint. Proof: refusal tests for a wrong owner type, a
  `link` owner, a note without a date, an undeclared field on revise and a derived collection, plus an accepted
  declaration and a revise of an existing plan that rewrites no row.
- [x] 6.2 Serve `owner_key` and `deferral` from the declared fields when the row is read, with `until` as
  stored. Name `no_owner_role`, `no_deferral_role` and a stored invalid declaration (`invalid_follow_up`) in
  `coverage`. Proof: a test shows the values, and all three coverage entries with the rows served and
  `complete` unchanged.
- [x] 6.3 Admit `agreed` in the Planning values registry spec as an editable attribute, validate it as a boolean
  on commitment values only, and set it on the three shipped commitment values. Pass each plan row's commitment
  and horizon attributes through. Leave Planning validation unchanged. Proof: registry tests cover the shipped
  values, an accepted vault value, a horizon value and a non-boolean; a census test shows the attributes on a row.
- [x] 6.4 Document `follow_up` in the scaffold reference that documents `dated`
  (`_Schema/references/planning-records.md`), and `agreed` where the scaffold describes Planning values. Say
  there that a vault commitment value marked `agreed: true` can hold only `waiting`, `cancelled` or vault-status
  items, because Planning validation keeps the literal `committed`. Proof: the scaffold leak test passes.

## 7. Delivery

- [x] 7.1 Add a user note, or put `User note: none` in the pull request when no person would notice it.
- [x] 7.2 Tell the census script's owner every departure from the contract first agreed with them:
  1. The subcommand is `evermatter agenda`, a lean command that reads no vault.
  2. The reply sits in the success envelope's `data`.
  3. A row's kind is `row_kind`, not `kind`.
  4. `commitment` and `horizon` are objects, `{value, attributes}`, not strings.
  5. `coverage` holds what was served and how; only `unchecked` makes `complete` false.
  6. With no token file set, the command mints, revokes and deletes its own expiring session; a mint failure answers
     `LOCAL_SESSION_UNAVAILABLE`.
  7. A cut at the cap falls in the part where the cap is reached: every earlier part is served whole, and later
     parts are only counted. Within that part, slices go by collection id, not by date.
  8. When the store cannot be read, every count is null and `rows` is null. When the read session times out
     or reaches its cost limit, the rows it titled are served, each untitled part of a collection is named
     `session_timeout` or `session_cost_limit`, and the counts stay exact.
  9. Past-dated open Records rows are not served, and each Records collection's window is named.
- [ ] 7.3 Complete the blind review, the integrated CI and the ordinary release.
- [ ] 7.4 Synchronize the deltas into the canonical specs and archive the change with `openspec archive`. Proof:
  the strict OpenSpec gate passes before and after the archive.

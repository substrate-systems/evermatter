## 1. Scope and latency classes

- [x] 1.1 Give every public command one latency class in `request_latency_contract.json`, and add the test that fails for a command without one.
  - Proof: `tests/test_request_latency_contract.py` passes, and it fails when a command is taken out of both rows.
- [x] 1.2 Record in `move-store-writer-out-of-process` which decisions D5 replaces.
  - Proof: its proposal names this change and the three decisions.
- [ ] 1.3 Audit the core's saves once a day, off by default, and report the result in the service's status.
  - Proof: `tests/test_save_audit.py` passes. `native/test_served_saves.py` audits the saves of the core itself without a difference.

## 2. Pieces

Each task closes when its piece's own change archives. That change holds the piece's tasks and proof. Section 3 holds them for reads 1.

- [ ] 2.1 The judge of the installed service (`judge-core-commands-on-the-installed-service`). The check that a pull request passes is a later change of its own.
- [ ] 2.2 Reads 1 (section 3), reads 2 and reads 3.
- [ ] 2.3 The writer design, checked by an independent critic (`move-store-writer-out-of-process`).
- [ ] 2.4 Writes 1.
- [ ] 2.5 Reads 4.
- [ ] 2.6 Writes 2.
- [ ] 2.7 The ancillary commands.
- [ ] 2.8 The protocol, with a setting that brings the Python listener and its filter back until 2.9.
- [ ] 2.9 Retirement of Python's core paths, after an explicit approval.
  - Before it: the core computes the list of due items itself. Until then the worker computes it, and during a recall the engine asks the door's copy of it, never the worker (D1, D10).
- [ ] 2.10 A core that can be neither closed nor killed stops the shutdown of the service from passing in silence. Today `collection_store/runtime.py` writes a warning, and nothing that a person reads tells of it. It holds back no switch: a core that its service cannot stop saves nothing once the service is gone.
  - Proof: a test holds such a core through a shutdown, and the service's next status names it.
- [ ] 2.11 Before a store-mode vault takes a source erasure: `source_eraser.py` also removes the text from the save journals of the core and from the `core.result.*` rows. Both keep it for days after a save, and the erasure of a store-mode vault is refused until then.
  - Proof: a test erases a source that the core saved, and finds its text in neither.
- [ ] 2.12 Before `save_evidence` or `save_source` may be switched on: a file that Python placed for a core which then died, and that the importer registered before the save was settled, goes or is named for the owner. Today it stays in the vault, and nothing is lost.
  - Proof: a test imports the placed file between the death of the core and the settling of its save.
- [ ] 2.13 Before `save_evidence` or `save_source` may be switched on: a save that a retry or the sweep settles gets the same work after it as one that answers its own call. Today `save_door.follow_settled` calls neither the `follow` of the kept file nor `_advise_text`, as `save_route.run` does. So the reading of the file waits for the file watcher or the next sweep, the upload is not released, the names of its tables are not stored, and the answer does not say what the text is near to.
  - Proof: a test settles such a save by a retry and by the sweep, and finds the same work done as after a save that answered.
- [ ] 2.14 Before the door hands saves over (`save_settle.arriving`): `IdempotencyStore.run` also does the work after a save whose token arrives with the request and is already saved. Today it only answers there, with and without a key, and only a test comes in this way.
  - Proof: a test hands over a token that is saved, and finds the line in the log and the heat once.
- [ ] 2.15 Before `save_evidence` or `save_source` may be switched on: the folder of the core's journals outlives a loss of power right after a vault's first save that places a file. `Route.grant` makes the folder and does not sync the one above it. It runs at every save, so it syncs only when it made the folder.
  - Proof: a test counts one sync of the folder above at the first grant, and none at the next.
- [ ] 2.16 Before bin saves may switch on, prove that Python places the side file and the core records its move (design D17).
  - Proof: `native/test_save_bin.py` compares the rows and files of both writers and checks refusal, a late rename and a dead writer.
  - Proof: `note::lifecycle::delete::tests::a_side_file_prepared_for_one_slot_cannot_commit_to_another` checks a change of slot.

## 3. Reads 1 (design D10)

- [x] 3.1 Answer page reads and records queries in the engine, and refuse every request that it cannot decide.
  - Proof: `native/test_read_page_parity.py`, `native/test_query_records_parity.py` and the parity tests beside them compare it with Python.
- [x] 3.2 Serve the owner's reads through the door, with the gate and the receipt.
  - Proof: `tests/test_read_door_serve.py` and `tests/test_read_gate.py` change the store, the policy and the writer in the middle of a read. `native/test_read_door_service.py` gets the worker's own reply from the real service.
- [x] 3.3 Compare live reads in shadow, and count what blocks the switch.
  - Proof: `tests/test_read_door_shadow.py`, and in `native/test_read_door_service.py` an engine that is wrong on purpose and one that is out of time.
- [x] 3.4 Cost nothing while the switches are off.
  - Proof: `test_with_the_defaults_a_service_runs_and_writes_nothing_for_a_door` in `native/test_read_door_service.py` finds each process and each file in a service with a shadow, and none of them with the defaults.
- [ ] 3.5 Replay recorded requests on a copy of the service's store, and judge both replies with the shadow's judge.
- [ ] 3.6 Run the shadow on the installed service over one night and one restart, until `this_release.blocks_a_switch` holds nothing that result 3 of design D10 does not allow, count every hand-back by its reason, and explain each `worker_busy` read before the switch.
- [x] 3.7 Before the first switch: compare a sample of the replies that the door has served with the worker's, and count them as the shadow does, so that every later release is judged live too.
  - Proof: `tests/test_read_door_on.py` has an engine that is wrong, a store that moves between the two replies, and the limits in number, time and memory. `test_a_sample_of_what_the_door_served_is_compared_with_the_workers_reply` in `native/test_read_door_service.py` makes the real engine's reply wrong under the real service.
- [x] 3.8 Before the first switch: let a door that is `on` rest as the shadow does after repeated deadlines, so that a slow engine cannot make every read wait.
  - Proof: `tests/test_read_door_on.py` counts how often a silent engine is asked, and `test_an_engine_that_hangs_makes_three_reads_wait_and_no_more` in `native/test_read_door_service.py` stops the real engine under the real service.
- [x] 3.13 Before the first switch: give a command back to the worker once a second read confirms that the door served a wrong reply, for the rest of the release or until its owner clears it.
  - Proof: `tests/test_read_door_on.py` has the confirmed difference, the ones that a second read does not confirm, a hidden page beside a store that moves, the other command, a door that starts again, a store that cannot be read and the owner's way back. The native test of 3.7 does it with the real engine and socket, and kills the door in between.
- [x] 3.14 Before the first switch: serve nothing while the launcher or the door is of a release that takes no sample, and let the owner withdraw a command without a restart.
  - Proof: `tests/test_read_door_on.py` offers a read as the launcher of 0.259.0 does, and withdraws and clears a command. `tests/test_read_door_end.py` has a door that keeps no samples. `tests/test_unattended_install.py` refreshes a launcher that lacks the read door.
- [x] 3.15 Take a withdrawal over to the next release: the command runs in the shadow there, although its switch says on, until that release's own comparisons forbid a switch no longer or its owner clears it.
  - Proof: `tests/test_read_door_on.py` has two releases with one store: a command that comes back after enough equal replies, one with a wrong reply in the shadow, the owner's decision in both directions with a third release after it, and the way back to the release that was wrong.
- [ ] 3.9 Turn the two commands on for the installed service, one at a time, each when it has the three results of design D10.
- [x] 3.10 Publish the engine with each release and keep it in a folder of its own beside the service, without making a release or an install depend on it (design D11).
  - Proof: `test_the_read_engine_cannot_hold_up_or_fail_a_release`, `test_a_retry_publishes_the_engine_wheels_of_the_first_build` and `tests/test_read_engine_install.py`. Release 0.259.0 has its wheels on PyPI.
- [x] 3.11 Every install and upgrade on Linux fetches the engine of its own release from PyPI, with a check of who published it, and goes on without it when that fails (design D11).
  - Proof: `tests/test_read_engine_install.py` with invented wheels and the real uv, also for an engine that comes after the upgrade; `test_an_engine_that_comes_later_starts_without_a_restart_of_the_service`, `test_a_staged_release_fetches_its_read_engine_and_goes_on_without_it`, and `test_every_release_path_fetches_the_read_engine_and_ends_well_without_it`.
- [ ] 3.12 Take the lease credential from the door again: the worker states the owner of the collection store over the control link. Do this before `on` becomes anybody's default (design D10).
- [ ] 3.16 Serve the hook's recall over REST under a name and a switch of its own, within half of the hook's time limit (design D10). The code is there; this stays open until its shadow on the installed service allows the switch.

## 4. Reads 2, search (design D10)

- [x] 4.1 Answer searches in the engine in both layouts, and refuse every search that it cannot rank as Python does.
  - Proof: `native/test_search_parity.py` compares the replies, the records and the log rows with Python's.
- [x] 4.2 Serve the owner's searches through the door: the release of every page that a reply names, the receipt, the log row, a time limit of their own, and no wait for a known refusal.
  - Proof: `tests/test_read_door_search.py`. `native/test_read_door_search.py` gets the worker's own reply from the real service, and holds each known refusal against the engine's.
- [x] 4.3 Compare searches in shadow, and show what callers would wait with the switch `on`.
  - Proof: the same two files, and the scoreboard in both layouts.
- [ ] 4.4 Run the shadow on the installed service, and check that the release's time limit fits (design D10, *The limit is a constant of the release*). If it does not, ship another one, and compare again from zero. Turn searches on when the command has the three results.
- [ ] 4.5 Before 4.4 or 5.6 turns a command on: decide from one day of the shadow whether the copies and the rehearsals of every command get a place of their own in the door. They get one when more than one in a hundred of the callers' searches and recalls found the shared place taken: `timed` in the `slots` lines of `handed_back` for the two commands, against their `reads` under `this_release`, less those handed back as `surface` (design D10, *One search or recall at a time*).
- [x] 4.6 Before 4.4 or 5.6 turns a command on: let searches and recalls read the names of files that the store does not own.
  The engine looks for the target of a link among the store's pages. When a file outside the managed folder alone has the
  linked name, Python shows the title of that file in an excerpt and the engine shows the name as written. A recall can
  also give another reason for a related page, or name a successor that Python leaves out. The page lookups of reads 4
  hold the rule already. Tests: one search excerpt, one related page and one replaced lead of a recall.
- [x] 4.7 Before 4.4 or 5.6 turns a command on: hand a search or a recall back when the order of two rows with one
  stored vector changes its reply. The engine ordered such copies by path, and the worker orders them otherwise.
  - Proof: a search and a recall over two pages with one text, in `native/test_vector_search_parity.py` and
    `native/test_recall_work_parity.py`, are Python's or are handed back.

## 5. Reads 3, recall (design D10)

- [x] 5.1 Answer recalls in the engine, and refuse every recall that it cannot put together as Python does.
  - Proof: `native/test_recall_parity.py`, `native/test_recall_day_parity.py` and the parity tests beside them compare the packets, the records and the log rows with Python's.
- [x] 5.2 Keep a copy of the worker's recall state in the door, and pass every recall while the copy may be out of date.
  - Proof: `tests/test_read_door_state.py`, and `test_what_is_due_since_a_moment_is_in_the_recall_right_after` in `native/test_read_door_recall.py`.
- [x] 5.3 Serve the owner's recalls through the door, and tell a caller each thing once.
  - Proof: `tests/test_read_door_recall.py`. `test_a_session_is_told_each_thing_once_with_and_without_the_door` in `native/test_read_door_recall.py` plays one session with the worker alone and with the door.
- [x] 5.4 Compare recalls in shadow, and name each part that the shadow leaves out.
  - Proof: the same two files, and the scoreboard in both layouts.
- [ ] 5.5 Serve what the hook of a coding agent asks over REST: its recalls (`/api/recall_context`) and its searches (`/api/search_memory`). The recalls are done: the door has a route and a switch of their own for them (`activate_context_rest`, off by default), and the judge reads their replies. The searches stay with Python until the engine answers one over REST and the door has a route for them; the shadow counts them as `surface`.
- [ ] 5.6 Run the shadow on the installed service, and check the time limit as in 4.4. Turn recalls on when the command has the three results.
- [ ] 5.7 Give the engine a timed series of its own in `latency-measurements.yml`, for page reads, records queries, searches, recalls and lookups, and run `native/test_recall_day_time.py` there. This comes before `on` is the default of any read command.
- [ ] 5.8 After the first release with recalls: have the worker send the English word sets of `recall/anaphora.rs` and the due-word pattern of `recall/units/session.rs` in the frame. The engine repeats Python's lists there, so a changed list has two places.
- [ ] 5.9 Before Python's core paths retire: port each form of the four commands that goes back to Python today, or take it out of the command by a decision of its own. The reason in the status stands in brackets.
  - Every command: a request over REST (`surface`; 5.5 is for the hook's). A vault that Python reads from its files (`file_mode`), and one with governance state that the engine does not decide on (`governance`). A vault whose reserved paths the worker could not check (`held_fs`), a page with a shape, a field or a type that the engine does not render (`page_unported`), and a name that the engine does not resolve (`name_unresolved`).
  - Page reads: a vault of the root layout (`vault_layout`). The parts `history` and `brief`, a next page (`more`), two options at once, and every option but `unit_ref`, `frontmatter_only`, `include_raw` and `offset` (`args_unported`). A page that a stored relationship starts from or points at, itself or in one of its units, and a unit that one starts from (`unit_links`), and citations that the engine does not render (`citations`). A page that has an approval (`approval`), and one that another page replaced or whose receipt cannot be checked (`replaced`). Every read that ends in an error, whatever its reason.
  - Records queries: every action but `query`, `find_title` and the list of collections, and a `detail` other than `full` (`args_unported`). The list of collections too, until the door can tell that the worker's count of waiting notes missed a save (`full_list`). The engine keeps its answer to that list for then; until then only the tests use it. Storage or a schema that the engine does not read (`collection_shape`), and a row with a link whose text Python derives (`projected_links`).
  - Records queries with child tables: a title lookup (`collection_shape`), a filter or sort on the table field, and a query on child rows or their columns (`args_unported`).
  - Searches: the pack of a `deep` search, which Python makes in the door. `deep` with `graph_enrich` (`graph_enrich_unported`), a question within `projects` (`projects_unported`), and a search that the reranker may order again (`reranker`). `people`, `filters`, a next page (`more`), a `limit` under one, and the options `mode`, `relations`, `categories`, `kinds`, `pending_write_refs` and `result_level` (`args_unported`). A search without words, which lists the newest pages, and a question with characters that Python may read in another way (`args_unported`). A small dataset whose values match (`dataset_values`), and a question that is too long to rank in time (`question_too_long`).
  - Recalls: `anchor`, `pending_write_refs`, `include_timings`, `purpose`, a conversation or a `task_refresh` without a turn, and a continuity token that names methods (`args_unported`). A host whose model orders the leads, and a name inside a longer word of the turn (`not_ported`).
  - Searches and recalls: a way to rank by vectors or by pictures that the engine does not carry (`vector_lane`, `image_lane`). The settings that leave them to Python (`surface`; `read_engine_settings.py` lists them).
  - What the worker still tells or finds for a recall: the upkeep item (`upkeep_due`), the episode advice (`episode_due`), and the list of what is due.
  - What the door hands back after the engine has answered: a refusal, which the worker words itself (`refused`), a reply that the release step changes in a place that the worker counts or cuts (`scrubbed`), one that names a page that may not leave (`withheld`) or that was replaced (`links_to_replaced`), and one that is too large (`reply_too_large`). A connected collection whose scheduled refresh is due or runs (`coverage_moves`), and one whose coverage the door cannot read from the store (`coverage_unread`). A records reply with text under a name that holds `handoff`, `prompt` or `resource`, while the engine keeps no list of the vault's folders (`names_unlisted`): the release step looks up the file names in that text, and the door would list the vault for each read. The engine keeps no such list yet for the root layout, where access rules stood when the door started, or where the door answers records alone.
  - This list is not complete. Before the task closes, every reason in `Reason` (`protocol.rs`) and every `Pass` of the door has a line here, or is named as one that passes by itself. `args_unported`, `not_ported` and `surface` each stand for many forms, so each place in the code that gives one of them needs its own line.
- [x] 5.10 Before any command is turned on: bring a walk for the private files that a name change crossed forward by the log of name changes, in place of a third walk that holds every change back. That walk stays for what the log cannot explain (design D10, *Serving*).
- [x] 5.11 Before any command is turned on: give the second look at a wrong served reply a place in the door that no copy and no rehearsal can take. It waits there for up to five seconds (design D10).
- [ ] 5.12 Before any command is turned on: read the memory of the door's Python process on the installed service, after a day of the shadow, against its limit (`EVERMATTER_READ_DOOR_MEMORY_MB`). Raise the limit or keep less when the door comes near it (design D10).
- [x] 5.13 Before reads of records are turned on in a vault that is its own root folder: measure them there. The engine lists no folder of such a vault, so the door lists the whole vault for each read (design D10). Measured through the real service on a made-up vault of that layout: with no rule, with a deleted page, and with a deleted page and a rule; for records with and without a column whose name marks free text, because such a column makes the release step list the vault once more. A counter in the door's process showed each listing. The door served every read within the time set for this task.
- [x] 5.14 Before any command is turned on: log a private folder before it is made, so that a list of the private files made meanwhile has it (design D10).
- [x] 5.15 Before searches are turned on: rank the pages by their words on the text index alone, and read only the rows of the best pages. Reading one row for each hit takes seconds when the rows are not in memory.
- [x] 5.16 Before recalls are turned on: the same for the ranking of a recall in a vault without access rules (`recall/reach.rs`). Both rankings share one loop (`search::lexical::best_first`).
- [x] 5.17 Before 4.4 or 5.6 turns a command on: compare the summary of a recall for the person also when only one of the two
  replies could name its caller's unsettled saves. Only the words about the saves stay out of the comparison.
  - Proof: `test_a_wrong_word_beside_what_a_summary_says_of_saves_is_a_difference` and the tests after it in
    `tests/test_read_door_shadow.py`.
- [ ] 5.18 Decide together in Python and Rust how to read a legal child table when its row schema requires a cell that no column shows. Python can withhold the collection because the projected row lacks the required cell.

## 6. Reads 4, lookups (design D10)

- [x] 6.1 Answer a folder, a dataset, the connections of a page and the Sources of a web address in the engine, and refuse what it cannot answer as Python does.
  - Proof: `native/test_browse_parity.py`, `native/test_dataset_parity.py`, `native/test_connect_parity.py` and `native/test_address_parity.py` compare the replies and the records with Python's.
- [ ] 6.2 Serve the owner's lookups through the door, and hold every reply of the door to the one rule of a release.
  - Proof: `tests/test_read_door_lookups.py`, `test_a_page_that_only_decided_a_reply_holds_it_back_once_it_is_withheld` there for each class of page without a record, and `native/test_read_door_lookups.py` in the real service.
- [ ] 6.3 Compare lookups in shadow, and ask once more after a first difference.
  - Proof: the same two files, and the scoreboard in both layouts.
- [ ] 6.4 Run the shadow on the installed service, and check the time limit as in 4.4. Turn each lookup on when it has the three results.
- [ ] 6.5 Serve the other reads of this group through the door: links to suggest, a note to prepare, and the tags and the history that `review_memory` tells. The lists for review follow with the engine's own operation for them.
  - Proof: the files of 6.2 and 6.3, `native/test_review_parity.py` and `native/test_suggest_parity.py`.

## 7. Closure

- [ ] 7.1 On the installed service, every command in `programme-public-warm` meets its row over one window, on Linux and on Windows.
  - Proof: a private report names the release and the window for each command.
- [ ] 7.2 Archive this change with `openspec archive`. Run the strict gate before and after.

## Save withdrawal (design D18)

- [ ] Record the store audit number and collection transaction heads before the first core save of an opening.
- [ ] Close the interval on withdrawal, resume its Python derivations after a restart and show completion in status.
- [ ] Run the withdrawal drill with both writers and a Python-only twin in Full CI.
- [ ] Check that the comparison sees a planted fault in each derived table.
- [ ] Derive the pages again that link to a page of the interval or name it, and take back one save of each open command in the drill.
  - Proof: the drill and `tests/test_save_rebuild.py` are red with a wrong row of such a page until the rebuild reaches it.
- [ ] Put the earlier text of a note back with `revert` in the drill, after a save by the core and a withdrawal.
- [ ] Judge what a save did against its request in the daily audit, by the exact rules of D12.
  - Proof: no difference over the conformance cases and the histories, and a difference for a lost line, a moved line, a changed word and a lost value.
- [ ] Remove outcomes and journals that are older than 30 days in the audit's daily run, also after a withdrawal.
- [ ] Hand an operation back to Python that no real request proved, by a list beside `_OPEN` that names the operations of each command.
- [ ] Ask 50 recorded requests of each command again, with both programs, on a private copy from before them. Count only the ones that the core saved, and name each command that has fewer.
- [ ] Change the shared config file under one lock, and read the switch back.
- [ ] Show the switches, the saves of each program, the reasons, the added time and what a rebuild left out in the plain `evermatter status`.
- [ ] Say in `docs/release.md` what to do before a release without save rebuild is installed.
- [ ] Measure the rebuild for 10, 1,000 and 10,000 saves in an invented vault on the runner.

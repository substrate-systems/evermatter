## 1. Scope and latency classes

- [x] 1.1 Give every public command one latency class in `request_latency_contract.json`, and add the test that fails for a command without one.
  - Proof: `tests/test_request_latency_contract.py` passes, and it fails when a command is taken out of both rows.
- [x] 1.2 Record in `move-store-writer-out-of-process` which decisions D5 replaces.
  - Proof: its proposal names this change and the three decisions.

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
  - Proof: `tests/test_read_door_on.py` has the confirmed difference, the ones that a second read does not confirm, a hidden page beside a store that moves, the other command, a door that starts again, a store that cannot be read, another release and the owner's way back. The native test of 3.7 does it with the real engine and socket, and kills the door in between.
- [x] 3.14 Before the first switch: serve nothing while the launcher or the door is of a release that takes no sample, and let the owner withdraw a command without a restart.
  - Proof: `tests/test_read_door_on.py` offers a read as the launcher of 0.259.0 does, and withdraws and clears a command. `tests/test_read_door_end.py` has a door that keeps no samples. `tests/test_unattended_install.py` refreshes a launcher that lacks the read door.
- [ ] 3.9 Turn the two commands on for the installed service, one at a time, each when it has the three results of design D10.
- [x] 3.10 Publish the engine with each release and keep it in a folder of its own beside the service, without making a release or an install depend on it (design D11).
  - Proof: `test_the_read_engine_cannot_hold_up_or_fail_a_release`, `test_a_retry_publishes_the_engine_wheels_of_the_first_build` and `tests/test_read_engine_install.py`. Release 0.259.0 has its wheels on PyPI.
- [x] 3.11 Every install and upgrade on Linux fetches the engine of its own release from PyPI, with a check of who published it, and goes on without it when that fails (design D11).
  - Proof: `tests/test_read_engine_install.py` with invented wheels and the real uv, also for an engine that comes after the upgrade; `test_an_engine_that_comes_later_starts_without_a_restart_of_the_service`, `test_a_staged_release_fetches_its_read_engine_and_goes_on_without_it`, and `test_every_release_path_fetches_the_read_engine_and_ends_well_without_it`.
- [ ] 3.12 Take the lease credential from the door again: the worker states the owner of the collection store over the control link. Do this before `on` becomes anybody's default (design D10).

## 4. Reads 2, search (design D10)

- [x] 4.1 Answer searches in the engine in both layouts, and refuse every search that it cannot rank as Python does.
  - Proof: `native/test_search_parity.py` compares the replies, the records and the log rows with Python's.
- [x] 4.2 Serve the owner's searches through the door: the release of every page that a reply names, the receipt, the log row, a time limit of their own, and no wait for a known refusal.
  - Proof: `tests/test_read_door_search.py`. `native/test_read_door_search.py` gets the worker's own reply from the real service, and holds each known refusal against the engine's.
- [x] 4.3 Compare searches in shadow, and show what callers would wait with the switch `on`.
  - Proof: the same two files, and the scoreboard in both layouts.
- [ ] 4.4 Run the shadow on the installed service, choose the time limit from `if_on_ms`, and turn searches on when the command has the three results.

## 5. Reads 3, recall (design D10)

- [x] 5.1 Answer recalls in the engine, and refuse every recall that it cannot put together as Python does.
  - Proof: `native/test_recall_parity.py`, `native/test_recall_day_parity.py` and the parity tests beside them compare the packets, the records and the log rows with Python's.
- [x] 5.2 Keep a copy of the worker's recall state in the door, and pass every recall while the copy may be out of date.
  - Proof: `tests/test_read_door_state.py`, and `test_what_is_due_since_a_moment_is_in_the_recall_right_after` in `native/test_read_door_recall.py`.
- [x] 5.3 Serve the owner's recalls through the door, and tell a caller each thing once.
  - Proof: `tests/test_read_door_recall.py`. `test_a_session_is_told_each_thing_once_with_and_without_the_door` in `native/test_read_door_recall.py` plays one session with the worker alone and with the door.
- [x] 5.4 Compare recalls in shadow, and name each part that the shadow leaves out.
  - Proof: the same two files, and the scoreboard in both layouts.
- [ ] 5.5 Answer the hook's session fetch, which comes over the REST path. The engine answers as the MCP surface does and refuses every other one, so these recalls stay with Python until then. The shadow counts them as `surface`.
- [ ] 5.6 Run the shadow on the installed service, choose the time limit from `if_on_ms`, and turn recalls on when the command has the three results.
- [ ] 5.7 Give the engine a timed series of its own in `latency-measurements.yml`, for page reads, records queries, searches, recalls and lookups, and run `native/test_recall_day_time.py` there. This comes before `on` is the default of any read command.

## 6. Reads 4, lookups (design D10)

- [x] 6.1 Answer a folder, a dataset, the connections of a page and the Sources of a web address in the engine, and refuse what it cannot answer as Python does.
  - Proof: `native/test_browse_parity.py`, `native/test_dataset_parity.py`, `native/test_connect_parity.py` and `native/test_address_parity.py` compare the replies and the records with Python's.
- [ ] 6.2 Serve the owner's lookups through the door, and hold every reply of the door to the one rule of a release.
  - Proof: `tests/test_read_door_lookups.py`, `test_a_page_that_only_decided_a_reply_holds_it_back_once_it_is_withheld` there for each class of page without a record, and `native/test_read_door_lookups.py` in the real service.
- [ ] 6.3 Compare lookups in shadow, and ask once more after a first difference.
  - Proof: the same two files, and the scoreboard in both layouts.
- [ ] 6.4 Run the shadow on the installed service, choose the time limit from `if_on_ms`, and turn each lookup on when it has the three results.
- [ ] 6.5 Serve the other reads of this group through the door: links to suggest, a note to prepare, and the tags and the history that `review_memory` tells. The lists for review follow with the engine's own operation for them.
  - Proof: the files of 6.2 and 6.3, `native/test_review_parity.py` and `native/test_suggest_parity.py`.

## 7. Closure

- [ ] 7.1 On the installed service, every command in `programme-public-warm` meets its row over one window, on Linux and on Windows.
  - Proof: a private report names the release and the window for each command.
- [ ] 7.2 Archive this change with `openspec archive`. Run the strict gate before and after.

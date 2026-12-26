# Tasks

## 1. Rule

- [x] 1.1 `graph_drain.server_without_a_drain` answers whether this process is the vault's server, outside store mode, with a drain that is switched off, could not start or died
- [x] 1.2 `graph_sync.bound_to_a_service` answers whether a server in this process holds this vault's rebuilds to its own lifetime; a command and a standby before its release do not
- [x] 1.3 `epistemic_graph._standing_marker_owns_the_pass` asks `server_without_a_drain`; there the caller registers the pass
- [x] 1.4 `index_sync.upsert_after_write` asks `epistemic_graph.request_outside_the_server`: a request of a command or a standby leaves a standing marker also for a write without a graph input

## 2. Proof

In `tests/test_first_graph_without_a_save.py`, unless another file is named.

- [x] 2.1 `test_in_a_server_without_a_drain_the_first_save_builds_the_graph_that_is_owed`: six of the 24 combinations of drain (switched off, died), first build (finished, stopped), act before the save (none, deletion, restore) and caller (request, background). Every value of each occurs at least once. A drain that starts later runs no whole build
- [x] 2.2 `test_a_process_that_is_not_the_vaults_server_leaves_the_owed_graph_to_a_drain`: a command after a finished build, alone and after a deletion; a command after a stopped build and a restore; a standby after a finished build
- [x] 2.3 `test_a_command_beside_a_server_with_a_live_drain_leaves_the_whole_build_to_it`: a real command in its own process. The test's process stands for the server and its drain is held until the command has ended
- [x] 2.4 `test_in_a_server_without_a_drain_the_next_save_pays_a_build_that_failed`
- [x] 2.5 `test_saves_while_a_server_starts_leave_one_build_to_the_drain_that_is_still_to_start`
- [x] 2.6 `test_saves_in_a_server_whose_drain_cannot_start_build_the_graph_themselves`
- [x] 2.7 `test_in_a_server_without_a_drain_a_save_during_the_build_ends_with_a_current_graph`
- [x] 2.8 `test_a_write_without_a_graph_input_builds_the_owed_graph_unless_a_command_asks`: a request of a command, a direct library caller, a request in a server
- [x] 2.9 In `tests/test_graph_replay_currency.py`, a background replay without a checkpoint leaves the marker standing in a server without a drain
- [x] 2.10 In `tests/test_first_graph_store_mode.py`, a store-mode server with the drain switched off is not a server without a drain. This checks the predicate, not a save

## 3. Delivery

- [ ] 3.1 The pinned OpenSpec version validates the change strictly, and the strict gate passes before and after the archive
- [ ] 3.2 A blind critic has read the proposal and the delta

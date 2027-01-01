These tasks moved from `make-vault-store-canonical` with their text and evidence. The evidence of 1.1 stays under 6.3 there. Each moved task names its old number there. Tasks 1.7 to 1.10 and section 3 are new: they give a box to steps that the source named without one. In their lines, a design reference (D8, D9, D15, D17, Open Questions) and a task number that this change does not hold name that change's design and tasks.

## 1. Retire file mode (D15 step 2)

- [ ] 1.1 (was 6.3) Run the acceptance set on native Windows/NTFS.
  - Evidence so far: the lines under 6.3 in `make-vault-store-canonical`. They name three hosted Windows runs, the cases still open on Windows and the stated reason for each Windows skip.
- [ ] 1.2 (was 6.2) Decide, on the projection cost measured on the canary and the rehearsal, whether a Cloud cell runs without per-write projection and exports Markdown on request; build that path only if chosen.
- [ ] 1.3 (was 7.5) Migrate Cloud cells after the owner's vault. Before a Cloud cell enters store mode, serve or retire the six `cell-*` entries of `cli_fence.ACCESS` (10.7).
  - Before `storeMigrationFleetDefault` turns on, stop re-admitting a cell whose last outcome is a failure: today cellctl admits every listed file-mode cell again at each hold, with a new 14-day restore point and a migration attempt each time. The same work adds the fleet default's rule to the hosted-tenant-cell requirement, whose re-admission scenario covers listed cells only.
  - Progress (2026-12-13): the second sentence is met. No `cell-*` entry of `cli_fence.ACCESS` declares `PAGES`; each declares `STORE`, `SELF_FENCED` or `NONE`. The migration of the cells stays open.
- [ ] 1.4 (was 10.9) Prove a Cloud cell backup carries the store database and restores it; measure the backup size and cost per cell.
- [ ] 1.5 (was 10.13) Remove the in-vault collection replica (design D17). Wait for 10.11, for 10.10's move to one machine, for file mode's retirement (D15 step 2), because a file-mode vault with a collection store hands over between two state roots through the replica, and for the owner's durability and vault-move decisions (Open Questions).
  - Meet every rule that D17 sets for removal: the register-only file, the named refusal for a routed vault with no store and no copy, classification at every start, the originals gate, the single-host file-writer predicate, and the spec deltas.
  - Make `export_member.copy_head` read a register-only `store_meta`, which holds no `commit_seq`, as no copy rather than an unreadable copy. Remove `runtime.flush_for_export` and `_replica_carries_live_head`, which only tests call, and give those tests a direct publish helper.
  - Done when: an upgrade census shows every collection row and original unchanged, a downgrade to the previous release serves and republishes, the originals and served-import handoff tests hold, a Cloud import of old and new archives installs the store, and no service path writes collection tables to the replica path.
- [ ] 1.6 (was 8.1) After the switch, delete the modules and paths listed in design D9 that only file mode uses, and the requirements that only describe them.
  - Gate (2026-11-27): the seven conditions of D15 step 2 (item 5, a route for a vault with an enrolled governance catalog, 10.12; items 6 and 7, tasks 1.11 and 1.12).
  - `collections rollback` is `RETIRED` on a store-mode vault, and its refusal names `store-mode rollback` (10.7). If this task removes `store-mode rollback`, give `collections rollback` a store route or remove the command.
- [ ] 1.7 Release `VAULT_STORE_FIRST_START_V1`: add it to `RELEASED` in `src/evermatter/collection_store/capability.py`, so a build after D15 step 2 migrates a file-mode vault at its first start (10.8). Release it in the release that ends file mode.
- [ ] 1.8 Release `VAULT_STORE_CLOUD_V1` before 1.3: add it to `RELEASED`, so a Cloud cell's `cell-init` migrates or rolls back on its upgrade hold's key.
  - Progress (2026-12-26): it is in `RELEASED`, on its own and before D15 step 1. It moves no cell by itself: cellctl renders a key only for a cell that `storeMigrationCellIds` or `storeMigrationRollbackCellIds` names. Tick this when the release that carries it is live.
- [ ] 1.9 Meet condition 4 of D15 step 2: two minor releases ship after D15 step 1, and both releases' notes name the release that ends file mode.
- [ ] 1.10 After 1.1 passes and before 1.6, lift `VAULT_STORE_WINDOWS_UNSUPPORTED`: `store-mode migrate` admits native Windows, and Windows takes the store-mode default.
- [ ] 1.11 Meet condition 6 of D15 step 2: an ordinary install can meet the preconditions of the move. `scripts/install-service.sh` or `init` sets up a loopback coordinator, the operator credential and a backup, or leads the owner through them.
- [ ] 1.12 Meet condition 7 of D15 step 2: a vault that its owner rolled back or keeps in files, and a vault with source erasure, each have a way to start on a build without file mode.

## 2. Public Stage 2 retrieval

These gates hold public Stage 2 retrieval, which ships after D15 step 1.

- [ ] 2.1 (was 5.4) Before unit results ship, compare search alone with search plus agent-followed unit-level links on tasks that span several pages, scored by outcome with the outcome evaluation's method, case by case with 95% intervals; rerun the graph-lane ablation with unit-level edges beside it.
- [ ] 2.2 (was 7.3, its second half) Run the outcome evaluation's planted-error, canonicity and graph on/off cases against the store-mode build again before public Stage 2 retrieval ships, comparing case by case with the file-mode build.
  - Owner decision (2026-11-22): run answer-quality and canonicity cases with a model before public claim-link retrieval ships.
  - Keep public retrieval off until 2.1 shows an outcome gain with a positive lower 95% confidence bound and 2.2 finds no reproducible store-mode regression on planted-error, canonicity, or graph cases that file mode passes.

## 3. Work that continues after the switch

Section 7 of `make-vault-store-canonical` lets the owner's vault switch while this work continues.

- [ ] 3.1 Keep the owner's first read after the warm-up within its budget (`store-load-owner-first-read`) on the owner's vault. The load drill meets it on a generated vault (`make-vault-store-canonical` 3.2).
- [ ] 3.2 Bring the owner's later reads within the owner's one-second read budget. The load drill reports those cells `unbudgeted` until the owner sets their bar (`make-vault-store-canonical` 3.2).
- [ ] 3.3 Bring a store-mode save within the owner's one-second save budget, set on 2026-11-17 (`make-vault-store-canonical` 2.2).

# Tasks

## 1. Protocol constants (D0)

- [x] 1.1 Mark each protocol and derivation constant with a one-line comment that says it keeps its bytes: salts, token tags, audiences, the issuer, hash domains, stored fences and schema ids.

## 2. Note identity: readers and writers (D1, D2)

- [x] 2.1 Add one accessor that reads note identity and returns an integrity error for two different values, and one writer that writes `evermatter_id`. Route every read and write through them.
- [x] 2.2 Keep a conflicting note in the index without an identity, resolve neither value, and report it in the audit.
- [x] 2.3 Update the scaffold's frontmatter reference and skill text to name `evermatter_id`.
- [x] 2.4 Ship every comparison over reference text through the stored spelling, collection grants included, in a readers release before the writer flip. Prove a rollback from the writers release with the product E2E's compatible-application step pinned to the published readers release (it covers the collection store), and with the other-scheme unit cases for the other stores.

## 3. Note identity: the rewrite job (D3)

- [x] 3.1 Add the governed rewrite job on `commit_pages`: preview with a plan ID, skip pages changed since the plan, resumable, receipt, and a reverse job for rollback.
- [x] 3.2 List in the preview the notes whose text names `exomem_id`.
- [x] 3.3 Run the job and its rollback on a copy of a production-sized vault, and record the counts and the duration.
  - Done on 2026-12-09 with the published release on a generated vault of production size. The rewrite renamed every planned page and refused the conflicting, empty and duplicate keys. The rollback restored every unedited page byte for byte and skipped the pages edited after the rewrite. A rollback interrupted part way resumed from a fresh preview without a partial chunk. A second preview of each direction planned no work. The counts and the duration are kept with the operator's private evidence.
- [ ] 3.4 Run the job on Cloud vaults one cell at a time, a sample cell first, under a production grant, no earlier than 2027-01-03 and without a notice (design D3). A cell's own tools refuse the start (`IDENTITY_REWRITE_OPERATOR_ONLY`), so add the operator's start inside a cell before the first run. The first cell waits for the owner's answer on the restart, the modification times and the stale approvals (design D3).
- [ ] 3.9 Later work: the rewrite's preview counts the sharing releases and procedure approvals that it would leave stale

## 4. Reference scheme (D4)

- [x] 4.1 Emit `evermatter://` for new references from one emitter. Resolve both schemes, and register MCP resources under both. After the flip, check that no tool result carries `exomem://` except where it echoes the caller's input.

## 5. Package and state (D5, D6)

- [x] 5.1 Rename the import package to `evermatter` in an announced freeze window. Ship the `exomem` alias package with the same module objects and `python -m` entry points, and re-target `kb_mcp`. Move the internal settings names and every in-process writer to `EVERMATTER_X` in the same commit.
- [x] 5.2 Add the explicit command that renames the state directory, the mode config and the import journals on Linux, macOS and Windows, after it stops and re-pins every installed service whose pin lies inside a moving location. Every location takes its name from one decision anchored on the state home, so a machine that never runs the command keeps working.
- [x] 5.4 Move the installer-owned paths, `%ProgramData%\exomem` and the local unit names (`$XDG_CONFIG_HOME/exomem`, `$XDG_DATA_HOME/exomem/service`, `~/Library/Application Support/Exomem`, `exomem.service`, `com.exomem`, NSSM `exomem`) through the installer and upgrade path: readers first, new installs on the new names, and an existing machine moves only on the owner's explicit request with an undo.

## 6. Cloud infrastructure (D7)

- [x] 6.1 Keep the exomem.io/ label and annotation domain, and the release.exomem.io API group, and record why in D7. New keys join exomem.io/.
- [x] 6.2 Move the image provenance assets to evermatter-image-*, with release recovery reading both prefixes. Keep the exomem-platform release and the installed host unit names, and record why in D7.
  - [x] 6.2.1 Move the product and executor metrics to `evermatter_*`: the metrics snapshot restores old names to new ones, and the executor's alert rules read both names for one release. Keep the four `exomem_hosted_scheduler_*` names until a schedules v2.
  - [x] 6.2.2 Accept both image-family predicate types in the release verifier, the admission policies and the chart profile, and keep the signer on the old type.
  - [x] 6.2.3 Flip the signer to `https://evermatter.ai/attestations/image-family/v1` in one commit that makes the new type `familyPredicateType` and moves it last in `acceptedFamilyPredicateTypes`. Flip only after every reader accepts both types (6.2.2); every release verifier image from v0.233.0 on accepts a repeated `--predicate-type`. Then prove admission on a real cluster: before the platform adopts the first release signed under the new type, run the hosted image-admission job with that release's digests. A run before the flip would need a separate test builder repository named in `cellctl.cellImageRepositories` and its own signed release, which costs more than the revert it would save. If admission refuses, revert the flip, and the next release signs under the old type again.
    - Evidence: the [hosted image-admission job](https://github.com/substrate-systems/evermatter/actions/runs/50555616756/job/155994326421) passed on v0.249.0, the first release signed under the new type.
  - [x] 6.2.4 After the release that serves `evermatter_executor_*` is live, drop `exomem` from the protected executor alerts' name pattern. v0.235.0 is the first executor image that serves `evermatter_executor_*`. The `ExomemExecutorMetricsAbsent` alert fires while an executor exports only the old names.
- [x] 6.3 Keep cell namespaces, secrets and cellctl tables under their names.
  - [x] 6.3.1 Make every reader of a cell namespace accept `exo-cell-` and `evm-cell-`: cellctl, the key custodian, the protected executor, the chart's admission, break-glass, operator-access and network policies, and the restore and node tooling.
  - [x] 6.3.2 Document `IDENTITY_CONFLICT` and how to clear each of its causes in the platform deploy runbook.

## 8. Names that a new install still creates (D8)

- [x] 8.1 Release one: every reader in the Python package and the scripts for a name in the D8 table accepts both names, with a test for each old and new name Done 2027-01-01: tests/test_renamed_sealed_version.py, test_renamed_view_stamp.py, test_renamed_managed_install.py, test_renamed_log_names.py, test_canary_systemd.py, test_upload_block.py. `upload_sender.sh` still reads three headers under the old spelling only; it ships with the server that writes them, and writers emit both, so decide it before the old spelling is dropped.
- [x] 8.2 Release one: a test reads a collection page that carries either view stamp, and replans a history entry and a fold sealed with either key Done 2027-01-01: test_renamed_view_stamp.py and test_renamed_sealed_version.py.
- [ ] 8.3 Release two, after 8.1 and 8.4 have shipped: writers follow the D8 table; a fresh temporary home holds nothing under an old name from this table after setup, one save and one history read
- [ ] 8.4 Before 8.3: the Rust engine under `native/` accepts both view stamps and both version keys, and reserves both stamp names, shipped in a release before any writer moves; 8.3 moves its writers with Python's

## 7. Compatibility window (optional for archive)

Archive this change after `rename-agent-surfaces-to-evermatter`, because both modify the same requirement. At archive, rename the requirement "Exomem Is the Canonical Internal Name" to "Evermatter Is the Canonical Internal Name", and update the spec's Purpose to match.

- [ ] 7.1 On or after 2027-11-23, review use of the alias package, the old state-path fallback and the state-move links, and remove each only with evidence from every supported platform. The D8 fallbacks are reviewed in the same pass.

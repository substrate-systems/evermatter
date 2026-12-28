<!-- authority:non-specification -->

# Evermatter Cloud local rehearsal (P3)

`adopt-exomem-cloud-plain-cells` tasks 5.1–5.3. This is one command. It
stands up the whole Evermatter Cloud stack on one machine and runs the twelve P3
steps from design.md in order. It then writes a JSON report with the 5.3
measurements and tears everything down.

It is the gate for P4: nothing is deployed to the real node until a valid
report says `"gates_node": true`.

```
cd infra/cloud-rehearsal
uv run --frozen exomem-cloud-rehearsal run --report cloud-rehearsal-report.json
```

It needs Docker (privileged containers), Node 24 with npm, git, and the
pinned `uv`. The standard run builds the control database with Substrate's own
migrator at the pin. The local-storage drill and the cellctl live suite use
cellctl's disposable-database fixtures, which also need
`CELLCTL_SUBSTRATE_CONTRACT_ROOT` set to a Substrate checkout that holds the
commits in `infra/cellctl/tests/fixtures/substrate-contract.json`. It needs
egress to GitHub, Docker Hub, the npm registry, PyPI and Hugging Face for the
builds. The stack itself has no egress.

The `Cloud rehearsal` workflow runs the same command on a GitHub runner.
Trigger it by hand before P4.

Exit codes:
- **0:** the report gates the node.
- **1:** the run recorded product findings (a failed step or a missed gating target).
- **2:** the rehearsal itself failed. Either a stage could not be stood up, or a step raised something other than a recorded finding.

`--harness-check` turns 1 into 0. Pull-request CI uses it, because there the question is whether the harness works, and the findings are in the report and the job summary. A manual dispatch of the workflow is the strict node gate.

With `--harness-check`, a failing step passes the check only when `known-findings.json` lists that step and its failure message contains the listed text. Every other failure exits 2 as a regression in the rehearsal. That includes a blocked step, an unlisted step, or a listed step failing for a different reason. A known finding whose step now passes is reported, so the baseline can be pruned.

`gates_node` is true only when all of the following hold:
- every step passed;
- every gating target was met (capture p95 is reported but informational on a CI runner: its 1 s target is re-measured on the node at P4 owner acceptance);
- the run is valid;
- no cross-lane defect was recorded;
- no distinctive phrase reached a log;
- every row's `ready` matches its pod.

`outcome.gate_blockers` lists whichever of those conditions failed.

## What runs

| Piece | How it runs |
|---|---|
| Kubernetes | The pinned K3s image (the same gate contract the cellctl live suite reads), privileged in Docker. Traefik, servicelb and metrics-server are off, and secrets are encrypted at rest. |
| Control database | PostgreSQL 17 with the four control-database roles. It runs Substrate's real `scripts/migrate.ts`, which also applies Substrate's real `scripts/exomem-cloud-grants.sql`. The pin carries every migration and grant cellctl requires, so the runner's schema needs nothing more. |
| Substrate | Cloned at a pinned commit (`substrate.SUBSTRATE_COMMIT`) and built with `next build`. `next start` runs in the gateway's pinned Node image on an `--internal` Docker network, so it can reach PostgreSQL and nothing else. A Traefik edge terminates TLS for `substrate.rehearsal.test`. |
| Gateway | Built from Substrate's `Dockerfile.exomem-gateway`. It is deployed by the platform chart's `cloud-gateway.yaml` behind a Traefik stand-in that terminates TLS for `mcp.substrate.rehearsal.test`. |
| cellctl | Deployed by the platform chart's `cellctl.yaml`, with its RBAC, admission policy and NetworkPolicies. It runs the real `run_loop`, under the chart's static seccomp profile (`cellctl.seccompProfile=Localhost`). The run copies the profile into the node and labels the node, as the k3s role does. After cellctl rolls out, a probe in its Pod requires `Seccomp: 2`, `EPERM` for splice, ptrace, `msgget`, `memfd_create`, `modify_ldt`, an `AF_TIPC` socket and a netlink socket with the audit protocol, and a working `AF_INET` socket and netlink route socket. |
| Cell | Built from this repository's `Dockerfile --target cloud`. The run builds three variants. `v2` is the same source rebuilt with a later build time, so it has a new digest. `broken` runs `cell-init` for real but never serves. |
| Object storage | An S3 double (Versity Gateway) on the Docker network. The real backup and restore Jobs run restic against it. |

A throwaway CA, made per run, signs both hostnames. Every client resolves
them to local ports and trusts only that CA.

## Faked or injected, never real

- **Email.** Substrate stores every emailed secret (invite, deletion token) only as an unsalted SHA-256 digest. The rehearsal mints the secret, seeds the digest the way the email path would, and uses the secret as the recipient would.
- **Paddle.** Checkout binding is seeded. Activation, past-due, recovery and cancellation are real signed webhooks, signed with the run's own secret.
- **B2 and Hetzner.** Both use cellctl's own doubles, and the key custodian runs its real watch loop over a B2 double. It runs from the rehearsal's cellctl image, which holds the key custodian package, not from its own image. Every per-cell key is the S3 double's one credential. D10's absence proof lists the live S3 double. The node-loss drill (`drill.py`) renders no custodian yet, so a new cell there has no backup key.
- **Neon and Vercel.** They are not involved: PostgreSQL is local and Substrate runs `next start`.

## Steps

1. **Invite.**
2. **Provision** a paid tenant (A): invite redemption, checkout, then a `subscription.activated` webhook. Timed until cellctl observes the cell running and ready. The target is under 3 minutes.
3. **OAuth MCP `tools/list`.** The stock MCP Python SDK OAuth client runs gateway 401, discovery, PKCE with `resource` (verifiers from the full RFC 7636 grammar), consent, a `127.0.0.1` loopback redirect and token. Warm `initialize` and `tools/list` are timed.
4. **Capture** (`save_source`).
5. **Paraphrased cited recall** (`search_memory`).
6. **Governed write (`create_note`) after a pod kill.** Owner-only modes are checked.
7. **Upgrade and recall.** Uses the owner's release route. The time includes the pre-upgrade backup.
8. **Forced canary failure.** The rollout pauses with `UPGRADE_READINESS_TIMEOUT` and the pre-upgrade snapshot is restored onto the previous image. The step then checks that a write made before the attempt survives.
9. **Read-only mode** through `subscription.past_due`, then recovery.
10. **Second-tenant denial.** A complimentary tenant (B) is added, then the step checks:
    - no cross-recall between tenants;
    - selector headers are refused;
    - forged and anonymous bearers are refused;
    - no network path from B's cell to A's.
11. **Backup and scratch restore.** A nightly backup runs for B, then the operator export path restores it into a scratch namespace. That restore must answer recall, report the same `governance-schema status` as its source, and accept a governed write.
12. **Deletion with absence proofs.** Account deletion runs through Substrate. The step then checks that each of these is gone:
    - the namespace;
    - the PVs;
    - the backup objects;
    - the wrapped keys;
    - the token.

A post-check scans the gateway, cellctl and cell logs for the run's distinctive phrases.

## Native Cloud import

The optional import journey runs the ordinary `exomem cloud import` command after provisioning.
It uses real Substrate HTTP, OAuth consent, PKCE, C5 rows, cellctl and import Jobs.
The CLI receives no prepared bearer token.
Versity serves versioned storage with TLS, and every actor trusts the run CA.
The CLI container shares Substrate's internal network and has no external route.

From the repository root, run the bounded journey:

```sh
uv run --frozen --project infra/cloud-rehearsal exomem-cloud-rehearsal run --steps 1,2 --cloud-import --report cloud-import-report.json
```

The report records source hashes, staged hashes, private receipt checks and cleanup evidence under `stages.cloud_import`.
The journey uses invented files and does not adopt them into governed notes.
The report remains partial and cannot gate the node.
The twelve P3 steps and their release criteria stay unchanged.
Production storage, browser CORS, large uploads and multiple nodes need their own acceptance evidence.

## Large agent-led import

`--large-import` proves `scale-agent-led-imports` task 5.1. It runs only on demand, as the `large-import` mode of the `Cloud rehearsal` workflow. It needs a runner with sudo, a loop device and the `dm_thin_pool` module.

A person's agent brings a large, realistic folder into a Cloud cell, then a second, media-heavy folder into the same cell. The cell runs on TopoLVM with a volume that holds both folders once, what the cell derives from them and one more copy of its lexical catalogue while it rebuilds. The volume cannot also hold the first folder's staged copy, so the run only fits when filing removes each staged copy.

For each folder the run does what an agent does:
1. Run `exomem cloud import <folder>` in the CLI container, as in the native import above.
2. Poll `observe_transfer` until the import is `done`.
3. File with the `manage_memory` operation `imports.file`: repeat `file` with the continuation of each reply until `filing` is `done` or `stopped`. The first folder starts with one `start` that bootstraps the Knowledge Base of the fresh cell; `file` carries on that run. Every call keeps the default, compact reply, and the run reads its control fields from it. The compact reply omits the inventory, the recorded stage and the filed count, so the run reads the `inspect_memory` operation `imports.status` with `view: "full"` for each page when `file` is done. If the compact `done` reply drops the residual that the run holds, the `compact_reply` criterion fails.
4. Read the residual, then call `transfer_memory` with `import_discard` and `confirm=true`.

The run judges what a person can find, and not whether the index queues are empty. For each folder it goes in this order: upload, file, wait for the **settle point** (300 seconds after the folder's last `file` call ended), take a reading, search for one marked file and open the hit by its path, discard, read the Sources back. After both folders it observes the cell until two hours after the last `file` call. A smoke run observes two times ten minutes instead. When the deadline does not leave room for all of it, the run observes for as long as one more reading fits, takes that reading (`when_the_time_ran_out`) and fails with a message that says how long it observed. The report then holds every reading up to that point.

The fixture generator (`large_import_fixture.py`) is deterministic. It writes its own manifest of path, size, SHA-256 and expected disposition. The pass criteria come only from that manifest:
- the stage's manifest proof is recorded, and the stage matches the files sent;
- every filed file has a Source whose SHA-256 matches;
- the residual equals the expected set, counted by reason;
- no write fails for lack of space;
- the search returns the marked file's Source page, and `read_page` opens it by its path;
- `consumed` equals the count of filed files, artifacts and text;
- the volume claim and the cell row stay at the fixed size (design D7: a local-storage cell publishes no limits and never grows).

Four more criteria judge search over the whole run (design D10). They stand under `stages.large_import.search.criteria`, and in the step summary as the folder `cell`:

- `census`: a reading runs every ten minutes, also while files are filed, and at each settle point. In every reading, each text page that was filed more than 300 seconds before the reading began has its exact row in the word index, and search does not hide it. A page that is not in order, or cannot be read, is looked at once more at the end of the same reading (`second_look` counts these). A page that is late in one reading fails the run, also when a later reading finds it in order. Each late page says `hidden` (the row is exact, but the page waits and search does not release it), `no_exact_row` or `unreadable`. A page counts as filed at the end of the `file` call after which the run object lists it.
- `sample_words`: the fixture's seed picks 50 text files, spread over all pages of both folders, and writes into each one word that no other file holds. A search for the word returns the file's page within 300 seconds after its `file` call ended. A late sample says what its page was at that time (`state_when_late`).
- `no_restart`: the cell's container has restart count 0 and no termination reason in each pod that served. The upload and the discard replace the pod on purpose; `pods.replaced_on_purpose` lists those pods.
- `meaning_search`: meaning search made some progress: fewer eligible pages are without it two hours after the last `file` call than at the settle point of the last folder, or none are left. Slow progress passes, because the goal is words within minutes and meaning over hours. When the settle point has no reading, the reading after one hour takes its place. A page is covered when its vectors in the serving sidecar are current and it does not wait for an index. `meaning.projected_finish_hours` divides the pages that are left by the pages that the second hour gained, and is `null` when it gained none.

A reading that could not be taken is `null` and passes nothing. At a settle point it fails the census, after three attempts. Between settle points it is listed under `gaps`, because an upload and a discard stop the cell. The report lists the first 50 late pages of a reading, and `large-import-readings.jsonl.gz` in the diagnostics artifact holds all of them. The state script needs `after_hashes` in the product's custody snapshot; without that field each reading is unread, and the run fails.

The report also records evidence that decides nothing: the waiting pages of each reading, how many of them search releases and how many have no exact row yet; the index queues at each settle point and at the end (`index_queues`, `index_queues_at_the_end`); the longest time that the word index's stored checkpoint stayed the same while files were filed (`search.word_index_checkpoint`); the kind, causes, refusal and result of each repair pass in the saved app logs (`repair_passes`); and the cell's memory by kind from `memory.stat` (`search.memory_by_kind`).

The platform chart leaves `cloudGateway.transferTools` off, and so does the rehearsal (`platform.TRANSFER_TOOLS_ENABLED`). While it is off, the cell refuses `observe_transfer` and `transfer_memory` with `CLOUD_GATEWAY_REQUIRED`. The run reports that refusal and makes the discard through the Substrate route instead. With the setting on, the same refusal fails the run. The step summary prints `observe_transfer.served` and `discard_call.route` for each folder, so a pass shows when the transfer tools were not exercised.

The first folder holds about 80 percent of the bytes, and the file count is 21,000 by default. That count fills more than four pages and a flat folder of more than one page. A hosted runner can file and index it, and then import the second folder, within the deadline. `--large-import-files` takes a larger count on a faster host. The byte total defaults to 10 GB and comes down with the runner's free disk. The generator shrinks bytes before it shrinks the file count, and the report records the size chosen and why.

The volume is 1.10 times `fullest_volume_bytes`, which the generator derives from the order that the run goes in:

1. The run stages the first folder and files it page by page. Each staged copy goes when its page finishes, so the folder sits once on the volume, beside what the cell derives from its files. A catalogue rebuild can run at the end.
2. The run discards the first folder's leftover, a few hidden files.
3. The run stages and files the second folder beside the first folder's filed bytes and everything derived from both. A catalogue rebuild can run at the end. This is the peak: both folders, the catalogue and other derived state for each file, one more catalogue copy and the import reserve.

The import reserve and the adoption ceiling come from the image (`cloud_import.reserve_bytes_from_env`, `client_artifacts.adoption_ceiling`), and the run stops if the cell reports other values. The catalogue and derived-state figures per file are estimates (see the comment in `large_import_fixture.py`); the report's `peak_volume_used` shows how far off they are.

The run passes only if the volume is below both of these:

- `staged_copies_peak_bytes`: the fullest that a run which files the first folder and leaves every staged copy reaches. That run holds the staged folder, a Source copy of each file that is not above the ceiling, and the derived state. It never reaches the second folder with the copies, because the discard removes them first.
- Twice the data (design D7).

Data that leaves the volume at or above either figure cannot show that consuming makes the run fit, and the plan is refused unless `--large-import-smoke` asks for a smoke run. The volume's pool is `5 x volume + 8` GiB and must stay within the node disk, which allows a volume of 17 GiB.

The exit code is 0 for `pass` (or `smoke_only` with `--large-import-smoke`), 1 for a recorded product finding or a failed criterion, and 2 for a harness failure. `--large-import-minutes` (default 325) is the scenario's deadline. It leaves 195 minutes for everything before the observation, because hosted runners differ much in speed. The run checks it between calls and also ends any call into the cell that is still running when it passes: it cancels a tool call and ends a kubectl call with `timeout` inside the node's container, so that kubectl itself stops. A script that a `kubectl exec` started in the pod runs on until it ends. The run then stops and reports what it finished as a failure. A call that the deadline ends is a finding (`deadline: true`) that names the call, where the run was (the folder and the number of the `file` call) and the seconds the call ran. The stage then carries `hang_evidence` next to the finding's ledger row (`latest_import`) and the saved cell logs: what holds the cell's write boundary (operation, holder kind and age), the last rows of the cell's mutation journal, the newest sample's readiness with its repair and retrieval state, and the agent's refusals. After the deadline the run reads evidence for ten minutes at most, each read for one minute at most; these limits end with the stage. As soon as the stage returns, the run writes the report and copies the logs that the stage kept to the diagnostics folder, before the post checks read the cluster (each log read for one minute at most). It writes the report again at the end. A step that the workflow's 350-minute limit kills during the post checks or the teardown still uploads the first copy.

Each page in the report keeps the counts and seconds of every `file` call on it (`file_steps`), the files filed per second and `filed_not_consumed`, the files that its calls filed and its `finish` did not consume. Each folder also reports `file_projection` (kept current after each call: the files filed and remaining, the files per second of all pages and of the newest page, the `file` call seconds that the rest needs at each rate, and the seconds left to the deadline), `file_seconds_by_page` (the calls, the seconds and the longest call of every page) and `paging_refusals`: the `MUTATION_BUSY` rows that the cell's mutation journal gained while the folder was paged, by command, and the refusals of the agent's own calls by cause (`holder_overdue`). The run repeats a refused call after its wait, counts the refusal and fails only when one call is refused 30 times; it does not require zero refusals. The journal row carries no cause, and a journal that rotated during paging (another file, by its inode, or fewer rows) reads as unknown (null). A run that the deadline or a failure ends during paging still reports `file_seconds_by_page`, `file_projection` and `paging_refusals`. The sampler also records the lexical repair result and duration from `/health/ready`, which shows that a rebuild waits for space but not the bytes. The bytes come from the `lexical_repair_finished` events in the saved app logs: each saved file's entry in `cell_app_logs` carries `space_waits`, with the number of waits and the last needed and free bytes. Both are null when the saved tail holds no `lexical_repair_finished` event at all, because a tail with no repair line says nothing about waits. The run saves the last 20 MiB of each file in the cell's app log folder to `cell-app-<label>-<file>` in the diagnostics artifact, next to `cell-pod.log`. It saves them before each pod replacement the run causes: before each folder's upload (label `<folder>-before-upload`) and before its discard (label `notes` or `media`). It saves them again at the end of the stage or on failure (label `end`). A replaced pod takes its log folder with it, so together the copies cover every pod that serves the run's tool calls. The short-lived pod between the import's prepare and import Jobs is not kept. A label names when a copy was taken: `media-before-upload` holds the pod that served after the discard of the notes folder.

The run saves the runner's kernel log (`sudo dmesg --ctime`) as `runner-dmesg.txt` in the diagnostics artifact, on a pass too (`runner_kernel_log`). When a step of the run fails, it also saves the log of cellctl's pod as `cellctl-at-failure.log` in the diagnostics artifact. It records them under `stages.large_import.import_failure_evidence`, each with the return code of its read (`runner_dmesg`, `cellctl_log`). It also lists the first 20 cellctl lines that name a failed import Job (`import_job_failures`) and their number (`import_job_failures_total`); both are `null` when the log read failed, and an empty list means the read worked and found none. Such a line carries the container's `reason` and `exit_code`, and an import Job that the kernel killed for memory shows `OOMKilled` there and a `Memory cgroup out of memory` line in the kernel log. cellctl reports the import's `error_code` as `IMPORT_OUT_OF_MEMORY` for that kill and `IMPORT_KILLED` for any other end without a report.

The report records, under `stages.large_import.measurements`: peak volume use, the cell's memory during the index build, `read_import_index` time per call, and wall time per phase. Each states its window and source. The volume and memory peaks are lower bounds from a 10-second sampler, and the sampler cannot read the cell while an import or discard Job holds its volume.

Runners differ in CPU speed by 2 to 2.4 times, so a timing from one run does not compare with a timing from another. The report's `environment` records `cpu_model`, `cpu_count_lscpu` and `cpu_mhz` from `lscpu` (`null` where `lscpu` does not give one). It also records the best of three passes of a fixed single-threaded workload (`host_speed.py`), which runs for a few seconds before any build: `host_calibration_zlib_seconds` for zlib compression, `host_calibration_sha256_seconds` for SHA-256, every pass, and the workload's definition (`host_calibration_workload`). SHA-256 runs about 6 times faster on a CPU with SHA-NI, so only the zlib seconds scale the timings, and the SHA-256 seconds tell an instruction-set difference from a general-speed one. Under `measurements`, `phase_seconds` and the page 1 `apply_seconds` of each folder stay raw, and `phase_seconds_per_calibration` and `apply_seconds_per_calibration` divide them by the calibration ratio (the zlib seconds over the reference), with the ratio in `calibration_scale`. The scaled values assume CPU-bound work, and the cell shares the runner's CPU with K3s, Postgres and the harness, so the raw values are the record. Without a calibration, the scaled values are `null`. The zlib seconds did not follow the cell's own CPU between two runners of one label (a ratio of 1.2 against 1.38 for the same `start` call), so the report also names the machine and calibrates with the work itself. `environment.host_provider` holds the DMI vendor fields and the runner variables that GitHub documents, and `environment.root_disk` holds the root mount (filesystem, source) and the block device behind it (model, rotational flag, the devices under a device-mapper snapshot); a fact that the host does not give is `null`. The notes folder's report has `start_call`: the thread CPU of the `command.body` span of the `start` call's row in the cell's call ledger, read from the ledger just before and just after the call. It is `null` when a reading failed or the window holds anything but one call that ran, and `ledger_rows_gained` says how many it held. Under `measurements`, `start_call_scale` divides that figure by `REFERENCE_START_CPU_SECONDS`, the same figure from a full-size run (GitHub Actions run 45964287999 at commit `f18c2fea77ef`; `null` for a smoke run or an unread call), and `page_file_seconds_per_start_calibration` gives each page's raw `file_seconds` beside `file_seconds_per_start_calibration`. The sampler's `cgroup_counter_growth_by_phase` gives each phase's growth of the pod's CPU and io pressure stall microseconds and of its bytes read and written (`null` where the pod's cgroup does not give them). The first reading of each counter is its baseline, so a phase counts only the growth after it, and a phase with no later reading is `null`.

To run it from a workstation with Docker, sudo and enough free disk, use the `--large-import` flag of `exomem-cloud-rehearsal run`. Dispatch it on GitHub with `gh workflow run cloud-rehearsal.yml -f mode=large-import`.

## Raw-data import

`--raw-import` proves that messy input survives a Cloud import as well as a local one, and runs only on demand as the `raw-import` mode of the `Cloud rehearsal` workflow.
The run generates a collection and its answer key with `benchmarks/collection_ingest/generate.py` (`--profile raw-standard --seed 7`), so new raw-data cases in the generator need no change here.
It sends the collection through `exomem cloud import` and the cell's MCP tools to a new vault, and to a second vault that first adopted another collection (`--profile small --seed 8`).
It copies each vault out with one streamed read-only `tar` of the pod's volume, which costs less than the owner export, and scores the copy with `score.py`.
It runs the same journey locally with `drive.py --profile personal`, then compares each key item between the two arms: a loss is an item that local kept and Cloud did not.
The exit code is 0 only on a pass, which means no loss on the first pass, no unknown read or measurement gap, and no changed, missing or copied pre-existing source page; run it with `--raw-import-python <interpreter with fastmcp and the server installed>`.

## Home import

`--home-import` proves that the cell files a sent folder by itself, with no client call to `file`, and runs only on demand as the `home-import` mode of the `Cloud rehearsal` workflow.
The run writes a fixture tree and its manifest: loose files, a nested folder, the members of an expanded zip, a non-UTF-8 text file, a zero-byte file and a hidden file, each with its own file time.
It sends the tree with `exomem cloud import --no-wait --label`: the CLI writes `filing: cell` and the origin into the stage's series file and makes no `file` call. The run reads the series file back in the pod, then deletes the pod so that the cell's start finds the file and registers the stage.
It deletes the pod a second time once the filing view shows the stage is being filed, polls `imports.status` with `view="filing"` until `done`, and copies the vault out with one read-only `tar`.
It checks the copy and the cell's own reports against the manifest: one Source for each eligible file with its `collection_path`, `file_modified` and origin fields, the left files listed with their reasons in the filing view's `left_out`, and counts that add up to the tree.
The exit code is 0 only on a pass. A stage that was `done` before the second pod deletion gives `incomplete`: every check held, and the restart proved nothing. The live run is not part of the unit tests; `tests/test_home_import.py` covers the fixture and every check.

## Owner export

The optional owner-export stage connects the real Substrate owner endpoints to C6,
the running controller, the export's step Jobs and versioned storage. It creates one
invented source in the disposable owner's cell and requests its export. When the
export is ready, it waits until no step Job, step pod, staging claim or verification
Secret of the export remains in the cell namespace. Next, it downloads the issued
version and runs the canonical archive verifier in the Cloud image.
It then expires only that fixture's row and checks deletion and return to Ready.

Select `owner-export` in the existing `Cloud rehearsal` workflow. This runs steps
1 and 2 before the C6 stage. It does not qualify a production node or enable a
production export flag. The default twelve-step rehearsal stays unchanged.

The stage enables `EXOMEM_CLOUD_EXPORTS_ENABLED` only in its isolated app. The Substrate control-plane app reads only the `EXOMEM_` spelling of its settings.
It uses the existing sealed network, synthetic sessions, migrations and grants.
The report retains source and image identities, archive digests, states and
cleanup observations. It records failures without provider URLs or credentials.

The pinned Versity store supplies TLS, multipart requests, versions and cleanup.
It does not implement provider encryption at rest. Use the separate B2 task 4.2
receipt for that proof; this stage makes no encryption or per-cell key claim.

## Protected-export relay throughput

`--relay-throughput` adds one reporting-only measurement after provisioning. It builds the protected-executor image, installs the chart-rendered executor at its chart resources (500m CPU and 384 MiB limits), seeds a generated 64 MiB object in the staging bucket, and reads it back from one pack-shaped Pod in sequential 8 MiB ranges through the executor's authenticated `range` route. The stage writes `stages.relay_throughput.evidence`: archive size, relayed bytes, seconds, range count, throughput in bytes and MiB per second, completion, any measurement error, and `largest_archive_bytes_at_deadline`/`largest_archive_mib_at_deadline`, the largest whole-8MiB object the measured rate projects into the 120-second measurement deadline.

The measurement never gates a node or the rehearsal: a slow or partial measurement is recorded as evidence. A pod line with an error, or with no byte relayed, sets `status` to `failed`: the report keeps the bytes, seconds, ranges and error, carries no throughput number, and the printed line reads `relay throughput: not measured (<error>)`. Harness setup failure still fails the rehearsal stage because the measurement did not run. Its boundary is explicit: it measures the protected relay and executor CPU/memory shape, not pause-copy, multipart upload, encryption, sealing or owner download. The disposable executor uses rehearsal PKI instead of cert-manager; the workload, Service, RBAC, NetworkPolicy and resource limits render from the platform chart. In this mode the diagnostics artifact also holds `protected-executor.txt`, the last 400 lines of the executor's log, which explains a refused range. Dispatch `Cloud rehearsal` with mode `relay-throughput`; the live measurement itself can run only in that CI/K3s environment.

## Interrupted operator restore

`--operator-restore-abort` adds one stage after provisioning. It also works with only steps 1 and 2 selected.
The twelve default steps stay unchanged, and selecting this option always keeps `gates_node` false.
Dispatch `Cloud rehearsal` with mode `operator-restore-abort` for the bounded CI proof.

From the repository root, run the same stage:

```sh
uv run --frozen --project infra/cloud-rehearsal exomem-cloud-rehearsal run --steps 1,2 --operator-restore-abort --harness-check --report operator-restore-abort-report.json
```

The stage takes snapshot S0 through the controller, then makes a governed write and a stable host sentinel.
It runs the shipped `cloud_restore.sh run restore` entry in one disposable operator container.
That container uses real K3s and the shipped one-cell break-glass role, with only the disposable cluster's admin configuration.
It mounts the exact disposable PVC directory read-only for one kernel event observer.
The observer watches both partial directory inodes before TERM, with no recursive watches or recorded filenames.
It records writer closure, partial file and root removal, and original root return in order.
Overflow makes the proof incomplete.
The configuration retains certificate verification and the cluster CA while using the K3s bridge address.
The object store uses HTTPS, and the cell image trusts the run CA.

A test layer preserves real restic for every command except this run's interrupted in-place restore.
After both original roots move, that restore creates distinct partial roots and stays an active writer until deletion.
The stage proves this state before sending TERM to the actual Bash child process.
The shipped recovery must stop the writer, restore both roots, resume the cell and resume controller reconciliation.
The interrupted operator run must exit nonzero even when recovery succeeds.

The report records helper source hashes, writer evidence, post-S0 data, ownership, readiness and resource absence before global teardown.
It checks recall of the post-S0 write and a new governed write with recall after recovery.
It also checks the stable host sentinel and owner-only modes, without comparing changing databases or caches.
The observer flushes its final state to stdout before exit; Docker retains that record after discarding the private tmpfs.
The diagnostics artifact includes `operator-restore-abort.log` and `operator-restore-abort-witness.json`.
A requested stage failure exits 2, including with `--harness-check`.

Ordinary governed writes do not initialize signed standalone custody, so signed custody recovery remains unproved.
This stage does not qualify production storage, the systemd launcher, natural restic failures or other signal paths.

## Original fixity

`--original-fixity` proves `verify-stored-originals` tasks 5.1 and 5.2 and `restore-original-from-operator-offer` task 3.2. It runs only on demand, as the `original-fixity` mode of the `Cloud rehearsal` workflow, after steps 1 and 2.
The stage seeds stored originals and plain notes in the synthetic owner's cell. It measures one table rebuild and two passes, takes a backup and sets the cell's fixity pass interval to 20 seconds.
It then loses three originals in turn: a suffix-less filed original, the pool object that two filings share, and a damaged pool object. For each loss it runs the two blocks of the restore runbook's "Restore one original" as written, waits on the cell's own passes, and checks that each affected row is `restored` or `verified`, its bytes hash to the binding, and the cell's readiness counts no unresolved original.
The runbook blocks open no exec session. The stage also checks that the pod, its start time and its restart count are the same before the first block and after the last.
The stage's `runbook_deviations` list each place where the rehearsal differs from an operator's run.
Seeding costs about 3 seconds per original on a GitHub runner, so the default 1,000 originals take about an hour of the job's 150 minutes.
Set the workflow inputs `original_fixity_originals` and `original_fixity_mean_kib` to change the fixture.

## Release rollout

`--release` proves `automate-cloud-releases` tasks 1.13, 1.15, 2.1 and 3.1. It runs only on demand, as the `release` mode of the `Cloud rehearsal` workflow, after steps 1 to 3. Dispatch it with `gh workflow run cloud-rehearsal.yml -f mode=release`.
The canary and two more cells run on the local storage domain. The baseline release and every later release go through the deploy token and the workflow script's own Substrate client.
Substrate inserts each cell at 10 GiB, which leaves the pool no slot. The mode sets each cell's row to the 4 GiB default before checkout, and step 13 stops, with the published slots in its evidence, when admission still has no room.
Each proof is a step record from 13 up. The steps cover the canary rolling at once, an idle cell rolling after its idle minute, a busy cell waiting, a second release leaving the running attempt pinned, a failed canary pausing the rollout and being restored, and the deploy token failing to clear the pause (step 22).
Step 24 runs the commands of three runbook sections in `docs/runbooks/cloud-platform-deploy.md`, byte for byte, while the pause from step 19 is still set: "Read and clear a paused rollout", "End a forward-only hold" and "Rotate a key under upgrade windows". Its admin-token clear is the proof that the admin token clears the pause.
The step reads the fenced `bash` blocks with a CommonMark parser, and fails by name when a heading is missing or a block count changes. It runs each block with `bash -o pipefail -c` and only `EVERMATTER_ADMIN_TOKEN`, `EVERMATTER_SUBSTRATE_URL`, `FIXED_IMAGE`, `FIXED_TAG`, `CELL_ID`, `KUBECONFIG`, `PATH`, `HOME` and `CURL_HOME`.
The `.curlrc` in `CURL_HOME` sets curl's `cacert` to the run's CA and `connect-to` to the Substrate port on this runner, so no command is edited. A command whose namespace, label or output differs from the rehearsal's fails the step as a runbook finding, with each block's exit code and redacted output in the evidence.
The run polls each rolled cell through its switch. An errored call fails step 23, and step 23 is blocked when step 14, which starts the first poll, did not pass.
When the broken release lands on the canary (step 18), a write loop starts. It writes a note with a unique title through the canary's switch about every 2 seconds and keeps each write that returned success with its time. A refused or errored write ends the loop and is not counted. A watch on the canary's row, independent of the loop, records when cellctl holds the canary for its attempt (`hold_kind` `upgrade`), which is when the cell stops.
Step 21, `acknowledged_writes_survive_and_no_broken_file_remains`, fails when no write was acknowledged, when the stop was never seen, when the last acknowledged write came more than 10 seconds before the stop, or when a search of the restored canary lacks any acknowledged write. Its evidence records the count and the gap from the last acknowledgement to the stop. A negative gap means a write was acknowledged after the stop began.
An errored poll keeps its UTC time and the first 120 bytes of the response body, with the deploy and admin tokens and bearer credentials removed. A plain-text `502 Bad Gateway` from the edge shows as such, not as a non-JSON body.
The Traefik stand-in gets the chart's `ServersTransport` settings: its idle backend connection timeout comes from `cloudIngress.gatewayIdleConnTimeout` in the chart's `values.yaml`. Its access log, filtered to 5xx answers, goes to `traefik.txt` in the diagnostics artifact. `gateway.txt` is the gateway's log, which holds lines only for warnings and errors. When a log is empty, the file says the command printed nothing.
Each poller keeps its MCP session open across calls, because the gateway limits the requests from an address to 120 a minute. No two pollers at 1 Hz overlap. An errored call names the gateway's error code, such as `RATE_LIMITED`.
Hand-set window annotations hold the cells back, because cellctl keeps a cell's window for the UTC day. A window opens only with 20 minutes of the hour left, so a run can wait for the next hour before step 16. Step 14 also waits past 00:00 UTC when fewer than 45 minutes of the UTC day remain, so no window spans midnight during steps 15 to 17; its evidence records `waited_for_the_next_utc_day_seconds`.
The chart's gateway hold budget is 0, which turns the hold off. The mode sets 40 seconds and records it.
The exit code is 0 only when every proof passed. The mode never gates a node.

## Move existing cells into the vault store (`--store-move`)

Dispatch it with `gh workflow run cloud-rehearsal.yml -f mode=store-move`. It runs after steps 1 to 3 on the P3 storage domain, so each move takes the stopped backup first.

Three cells hold pages, a record collection and a plan on the published image that `images.PUBLISHED_CELL` pins, a release without the store capability. cellctl updates them to this build and does each move from the chart values that an operator edits:

- Cell B is named too early. Its attempt fails, it keeps its files, and an open window starts no second attempt. After the update, `storeMigrationRetryAfter` permits one, which stops halfway because two page names differ only by case. The cell must still serve its pages, records and plan, and take a backup. The node then kills the next permitted attempt while it runs, and the cell must pass the same checks. The attempt after that succeeds.
- Cell A, the canary, moves inside its own update.
- Cell C is named while it waits for the update and moves inside it, in one stop. It then restarts, takes a nightly backup, goes back to files, and moves again on the image it runs.

Step 25 then proves the backup of a cell that is saving. The runner copies cell C's volume at the moment when the collection store's copy in the vault is between two versions, and puts that copy in place before the next backup reads it. Cell C goes on from the copy. The backup is also restored into a scratch namespace, together with the cell's coordinator database, and the restored cell starts twice. Both cells must serve every page, row and plan item that cell C had acknowledged by then.

Step 26 then takes cellctl away during a move. Cell C goes back to files and is named again. cellctl gives the move its restore point and applies the target, which the annotation `exomem.io/target-applied-at` on the cell's StatefulSet shows. At that moment the harness scales cellctl to no replica. Once the cell's pod is Ready, the harness saves a page, a row and a plan item. After the readiness deadline it deletes the pod and starts cellctl again. cellctl ends a move's hold only in a pass that sees the pod Ready. So it can now go back to the restore point, and the save is lost, or it can find the new pod Ready and keep the move. The step passes either way when the cell agrees with itself. After a restore the cell keeps files, its row says `failed` and the save is gone. After a kept move the cell is in the store, its row says `moved` and the save is there. In both cases the cell must serve again within cellctl's limit for a restore, and must hold everything that it had acknowledged before the hold. The step's evidence gives the `outcome`, the saves made and lost in `saves_in_between`, `seconds_from_the_deletion_to_serving` and the hold. The gateway can refuse the save while the cell's row is in its hold. `saves_in_between` then shows that no save was made, with the gateway's answer. When the cell took no save and the last answer was no refusal, the loss is not known, and the step fails at its end with the rest of its evidence recorded. The cell then stays named with its window open for three minutes, and the step fails when cellctl starts a hold that the step did not ask for. It also fails when cellctl is not back at its replica count at the end. After a restore it leaves the rollout paused, as cellctl does for a missed deadline.

Each cell also holds two pages whose front matter does not parse, and every move and the way back must keep their bytes. Before the first move of A and C and the last attempt of B, the harness writes two more states into the stopped cell's volume: a page that the word index has no row for, and an index row without its body offset, as an earlier release wrote it. `<cell>_before_the_attempt` in the step's evidence shows them.

The mode names one cell at a time, as an operator does. After every step it reads each page, record and plan item the cell ever acknowledged, then saves one more of each. `holds` in the report lists every hold of every cell; an attempt that no proof asked for fails the run.

The mode does not measure a large vault. `store-mode-measure` does that.

## Catalogue pre-warm

`--catalogue-prewarm` rehearses `cellctl.cataloguePrewarm` for `warm-cell-catalogue` tasks 3.1 and 3.4. It runs only on demand, as the `catalogue-prewarm` mode of the `Cloud rehearsal` workflow, after steps 1 and 2.
It adds a second synthetic tenant, gives its cell a vault of 12,000 generated notes by default, and publishes one release for each scenario that upgrades the cell.
One run holds one set of scenarios, because all of them would outlast the workflow's 140-minute step. Task 3.4 needs these three runs:

```bash
gh workflow run cloud-rehearsal.yml --ref <branch> -f mode=catalogue-prewarm -f catalogue_prewarm_scenarios=upgrade
gh workflow run cloud-rehearsal.yml --ref <branch> -f mode=catalogue-prewarm -f catalogue_prewarm_scenarios=memory-limit
gh workflow run cloud-rehearsal.yml --ref <branch> -f mode=catalogue-prewarm -f catalogue_prewarm_scenarios=vault-size -f catalogue_prewarm_notes=30000
```

| Set | Scenarios | Expected step time (estimate) |
|---|---|---|
| `upgrade` (default) | Completed build, unfinished build, insufficient capacity | 65 to 105 minutes |
| `memory-limit` | Completed build, near-limit build, killed build | 65 to 115 minutes |
| `vault-size` | Serving alone, completed build, large-page build | 85 to 135 minutes |

The estimates are rough. The upper ends add the waits for a UTC hour that has enough time left, and for `vault-size` a build time in proportion to the notes. The step time of the two new sets is unmeasured.
The upper end for `vault-size` leaves about five minutes of the 140-minute step. A scenario also waits for 00:05 UTC when it could cross midnight, so start this set before 20:00 UTC.
`vault-size` at 30,000 notes is the run with a larger vault than task 3.1's. `memory-limit` is the run near the memory limit.

**What this mode measures.** It measures the upgrade of a cell that found its vault on disk when it started. The stage starts the new cell once, stops it through its control row, writes the notes to its volume and starts it again. The first upgrade begins only when a search finds the notes and the catalogue holds a page for each of them.
The notes are written by the helper pod that `cloud_restore.sh` uses, because a restored cell is the closest case. It also finds a whole vault at its start, builds its catalogue once and gets no file event for any note.
**Not covered here: many files written straight into the vault of a running cell.** That sends the cell a flood of file events beside its own catch-up pass. A pass of this mode says nothing about that case. The large-page build still writes its five pages into the running cell.

**A serving container that ends outside a planned stop fails the scenario at once**, with its termination reason and exit code. This holds for the canary's cell too. The stage never retries past it, and it saves the evidence before it lets the cell recover.
After each planned restart the stage sends one ordinary request, because cellctl reads no idle time from a process that has had no request.

**Why the run near the limit lowers the limit instead of adding notes.** A vault whose build fills 1536 MiB would be many times larger than the default one. Its build could reach its own timeout, and its seeding and restarts would pass the step limit. The set therefore measures what the completed build cannot reclaim and sets the limit from it: 1.3 times that for the near-limit build and 0.7 times that for the killed build. Every finished build gives that measurement, also when another check of the completed-build scenario fails.
These runs do not prove a build that needs close to 1536 MiB. That vault size stays an extrapolation from the builds of 12,000 and 30,000 notes.

Each release's image holds the same product with the parser version raised by one, so the cell's catalogue identity changes as it does for a release that changes how pages are parsed.
The platform turns `cataloguePrewarm` on and sets the upgrade window's idle and force minutes to the 1-minute floor.
The build timeout and resources stay the chart's values, except in the near-limit and killed builds. The stage reads them back from cellctl's Deployment, records the timeout and sizes the insufficient-capacity scenario's filler pod from the CPU request.
For the near-limit and killed builds the stage writes a lower memory request and limit into cellctl's setting and into the admission policy that pins it, and puts both back afterwards.
The stage reads adoption and rebuilds from the cell's structured log events `staged_catalogue_adoption` and `lexical_catalogue_materialized`, which keep their fields through a cloud cell's log redaction.

| Scenario | Precondition the stage sets up | What the stage asserts |
|---|---|---|
| Serving alone | The cell with its whole vault searchable, no release published and no build beside it. | For ten minutes, with a search each minute and an edit about every two and a half minutes, the serving container does not end, answers every search and writes every edit. A container that ends here ended without a build beside it. |
| Completed build | An idle cell with a running build. The stage keeps the cell busy until the build pod runs, then lets it go idle. | The idle attempt waits for the build. The new pod logs adoption outcome `adopted` and no catalogue build with route `rebuilt`. Its live catalogue holds a page for a note written after the build. The vault manifest (size, mtime and SHA-256 of every file) taken before the window opens differs from the one after the restart only in the paths that the edit wrote. Manifests just before and after the edit measure those paths: they must add the edited note and remove nothing, and a governed write may also update indexes and the log. The cell's background work can add disclosure events to the governance journal after the save's answer. The check accepts a journal only when its content before the window and just after the edit is unchanged and every added line is such an event; `vault_changes.journals` holds the kinds, the counts and the times. The product's own check of every journal, against its numbers, its hashes and the head that the cell records outside the vault, must find no lost event of any kind; `governance_journals` holds what it found. A cell may answer that it is busy, or accept a save and write it later. The stage sends a busy save again after the wait that the answer names, and the second manifest waits up to 120 s for the save to be applied and for its note to be on disk. The stage keeps sending requests while it waits, because an idle cell stops for its upgrade. |
| Unfinished build | A forced-attempt boundary that falls while the build runs. The stage keeps the cell busy so only the boundary can start the attempt. | cellctl cancels the build. One pod watch on the cell's namespace shows every build pod deleted before the serving pod begins to stop. The new pod adopts nothing and logs a catalogue build with route `rebuilt`. |
| Insufficient capacity | A filler pod that leaves the node less free CPU than the build requests, so the build pod stays unschedulable. | The waiting build does not defer the idle attempt, which starts before the hour's forced boundary. The pod watch shows the build pod deleted before the stop. The new pod adopts nothing and logs a catalogue build with route `rebuilt`. |
| Near-limit build | A build memory limit 1.3 times what the completed build could not reclaim. | Everything the completed build asserts, and that the build reached its limit: the kernel reclaimed page cache there and the build still completed inside its timeout. The build's pod has the same limit and holds slightly more, so the kernel usually counts the hit on the pod, where the container cannot read it. The proof is then the container's memory peak at the limit together with pages that waiting tasks freed (`pgsteal_direct`), a counter that does not say whose tasks they were. `limit_pressure` names the evidence used and each counter that could not be read. |
| Killed build | A build memory limit 0.7 times what the completed build could not reclaim. | The build container ends as `OOMKilled` and the build as failed. The pod watch shows one build pod in the window, while the stage keeps the cell busy for three more cellctl passes. The serving pod answers every request until the idle attempt. The attempt records outcome `failed`, and the new pod adopts nothing and logs a catalogue build with route `rebuilt`. |
| Large-page build | Five invented pages beside the notes, each with 40,000 wikilinks, web addresses, Markdown links or open double brackets. One of them is a single line. | Everything the completed build asserts, over the vault with those pages in it. |

Each scenario without a finished build also asserts that cellctl logged the missing build once with its outcome, and that `cloud-catalogue-build-missed` started to fire for the cell during the upgrade. The completed builds assert that it did not. The stage reads both from cellctl's log. The cluster has no alert receiver, so the alert's delivery is not rehearsed.
A scenario whose precondition does not hold fails. It never passes without the proof it was built to give.
The completed-build scenario records each check before the stop without ending there. It still watches the stop and the upgrade, and any failed check fails it at the end. It reads the staged copy and the edit separately, so a lost reading of one leaves the proof of the other. Each scenario's `failed_checks` holds what every failed check saw.

After each scenario, a gate reads whether the cell is fit for the next one. The gate passes when all of these hold:
- the control row shows the cell running and ready, with no hold, on the release the stage published last;
- the cell's StatefulSet carries none of the upgrade hold annotations (`exomem.io/hold`, `hold-started-at`, `previous-image`, `upgrade-target`);
- the fleet rollout is not paused.

The gate rereads for up to 75 s, two cellctl passes, so a state that the next pass converges does not count. A paused rollout fails it at once, because only an operator resumes one.
Each scenario records the gate's result as the check `cell_settled_after_the_scenario`. A failed gate also marks every scenario left `BLOCKED` with the gates that failed, so none waits 25 minutes for a cell that will not settle.
The harness never resumes the rollout or clears a hold.

A scenario that stops early can leave its published release untaken. Before the gate, the stage then opens the cell's window and waits up to 25 minutes for the cell to run that release, and records the result as `recovery`. A cell that is held, or that never takes the release, fails the gate.

The stage keeps its diagnostics in `catalogue-prewarm/` in the run's diagnostics artifact:
- `<cellctl pod>.log`: cellctl's log for the whole stage, one file per pod, because changing the force minutes or the build's resources replaces the pod;
- `<scenario>-statefulset.yaml`: the cell's StatefulSet with its field owners (`--show-managed-fields`), read after the gate;
- `<scenario>-events.json`: the cell namespace's events;
- `<scenario>-pod-<pod>.log`: the log of each pod that replaced the serving pod;
- `serving-samples.jsonl`: one line for each sample of the serving container of both cells, about every 5 s, and of the build container. It holds the restarts, the last termination reason and exit code, the memory in use, its peak and limit, the memory by kind from `memory.stat`, the kernel's memory kills and the catalogue repair state from readiness.

A scenario that fails also writes, before the cell recovers and for both cells:
- `<scenario>-failure-<cell>-current.log` and `-previous.log`: the serving container's log and the log of the container before it;
- `<scenario>-failure-<cell>-pods.json`: the pods with their container states;
- `<scenario>-failure-catalogue-events.json`: the `lexical_repair_*` and other catalogue events from the cells' structured logs;
- `<scenario>-failure-runner-dmesg.txt`: the runner's kernel log, which names a process that the kernel killed for memory.

A container that ends after the scenario's last read writes the same files as `<scenario>-late-failure-*`.
A stage that stops early writes them as `stage-*`, with `stage-statefulset.yaml` and `stage-events.json`.
Each scenario's `states` list records the StatefulSet's images, replicas and hold annotations with `target-applied-at`, the control row and the rollout's `paused`, `error_code` and held cell. A new entry starts whenever a poll reads a change, and it names that poll.

For each scenario the report records each serving pod's restarts, last termination and highest memory by kind as `serving`, and its newest repair events as `lexical_repairs`.
It also records the build Job's start, end and outcome, the stop and ready times, the build container's CPU and memory peaks and the configured build timeout.
For each build it also records the vault's notes and bytes, the build's memory limit, how often the kernel counted a hit on the container itself, the pages that its tasks freed, and the highest sample of its non-reclaimable memory. That is anonymous and shared memory with the kernel's own, without page cache.
The insufficient-capacity build never runs, so its peaks read "no build container ran".
`summarize.py` shows them in the job summary.
The stage's `deviations` list each place where the rehearsal differs from a production upgrade.

Set the workflow input `catalogue_prewarm_notes` to change the vault size, from 1 to 30,000 notes.
The default of 12,000 notes of about 4 KiB aims at a build of 120 to 330 s. A larger vault scales the scenarios' time limits in proportion. The measured build, stop and run times are in task 3.1's evidence in `openspec/changes/warm-cell-catalogue/tasks.md`.
The completed-build scenario records the build time as an observation. It fails when the build ends before the cell has been idle long enough to show the deferral.
The unfinished-build scenario waits for a forced boundary between :30 and :59 of a UTC hour.
cellctl re-dates the window annotations at 00:00 UTC, so a scenario that would cross that time waits until 00:05 UTC. Each wait counts against the 140-minute step limit.
The stage never gates the node.

## Report

`schema: exomem-cloud-rehearsal-report-v1`. It records:
- the pinned inputs and image digests;
- every host adaptation and every rehearsal overlay on the chart (storage class, cellctl doubles);
- each step's status, seconds, evidence and failure;
- the 5.3 measurements against their targets;
- the cross-lane defects found, with their owners.

It never contains a secret.

Logs are snapshotted after every step, and again before each in-step pod replacement: the upgrade, the canary, both read-only transitions and the backup window. The content-free check therefore covers pods that are later replaced or deleted.

The run is marked not valid, and cannot gate the node, when the cell image was supplied with `--cell-image` or when only some steps ran (`--steps`).

## Host adaptations

K3s-in-Docker adaptations are detected, applied only where needed, and each one is listed in the report:
- cgroup v1 hosts;
- hosts that withhold CAP_SYS_RESOURCE;
- image GC on a shared disk;
- system images imported instead of pulled.

`--gateway-build host` is for machines whose `docker build` cannot reach the npm registry with a trusted CA. It assembles the gateway image's final stage from a host build, and the report records that it did.

## Store mode on Cloud cells (store-mode-measure)

The `store-mode-measure` mode measures a store-mode Cloud cell against file mode for the store-on-Cloud go/no-go gates. It runs three jobs on GitHub-hosted runners and needs no cluster. Each cell is a pair of Docker containers that cellctl's own render defines: cell-init, then the serving container, with the rendered command, environment, Secret values, CPU and memory limits, user, read-only root and mounts. The backup, restore and export-pause Jobs come from cellctl's renders the same way. The operator preparer comes from the operator export runbook's command.

| Job | Arms | Gates |
|---|---|---|
| A | main A and main B on the main image in file mode; a store arm on the branch image, migrated by cell-init | G2 |
| B | file A, file B and a store arm on the branch image | G3, G5, G6 |
| C | one full vault and one small vault on the branch image | G1 inputs, G7 |

Job B measures the bytes that each ladder backup adds with retention off. It then uses an hourly backup with retention on for the restore check.

The branch image is this checkout's `cloud` image with `vault-store-cloud-v1` released. `release_store_cloud.py` adds the capability when the checkout lacks it. The vault comes from `scripts/synth_vault.py`. A probe container beside each arm reads its queues in its own cgroup, and every CPU and memory figure comes from the arm's cgroup on the host. The read budgets come from `request_latency_contract.json`. G2's hold check reads each governed write's `boundary_hold_ms` from the store arm's own mutation journal (`logs/mutations.jsonl`), the same population that the serving process's hold ring takes, and judges the p99 of the write pairs' window against the `governed-write-hold` bar, which needs at least 100 holds.

Every arm runs with `EVERMATTER_RECALL_REEMBED=off`. A fresh vault's first-start recall rebuild exceeds the phase budgets. The report's `configuration.arm_environment` records the setting.

Jobs A and B also run every arm with `EVERMATTER_DISABLE_EMBEDDINGS=1`. After cell-init migrates the vault, the store's vector drain stamps every page again (`vault_store/vectors.py`). The seed vault holds no vectors, so this work exceeds the phase budgets. The store-load drill that sets the read bars also runs with embeddings off. Job C keeps embeddings on and measures startup through readiness. The summary and the report's `configuration.arm_environment` name the settings. Serving performance during vector catch-up still needs evidence before canary admission.

The report's `quiescence` record adds up each phase's waits for quiet arms. For each arm, it counts the sampled seconds in which queued work or CPU kept the arm busy, so that an overrun phase names the arm and the condition that held it.

Each job has phase budgets (`store_measure.BUDGETS`): the plan's, with longer vault phases, because at the load target an arm's catalogue build and start work outlast the plan's vault phases. A phase that spends its budget stops, and the job fails its own budget check before the step's timeout. `store_measure_gates.py` holds the gate arithmetic.

The report holds every measured figure and leaves the job only as `age` ciphertext, encrypted to the dispatch's `report_recipient`. The mode uploads no diagnostics and runs no `summarize.py`. The log and the step summary carry verdicts only.

To run one job, dispatch the workflow:

```sh
gh workflow run cloud-rehearsal.yml --ref <branch> -f mode=store-mode-measure -f report_recipient=<age public key>
```

Locally, a reduced run takes a built image and smaller sizes, for example:

```sh
uv run --frozen exomem-cloud-rehearsal store-mode-measure --job c --report-recipient <age public key> --report c.json.age --branch-image <tag> --pages 400 --small-pages 100
```

Exit codes: 0 when every judged gate passes and every phase kept its budget; 1 for a failed, incomplete or mix-dependent gate or an overrun phase; 2 for a harness failure. Job C's import release restores the store-mode volume's Cloud export into a new file-mode claim of the same cell. The pause's staging is packed by the product's own export streamer, then tarred and encrypted by the Cloud import client's code to the recipient from cellctl's rendered `prepare` Job. A container on the import's own Docker network serves the archive over https with a run-made certificate (`tls.py`), and the import Job runs on the branch image with that CA added (`build.trust_rehearsal_ca`). G7 counts the run only when the import wrote its store-release intent.

## Local-storage node-loss drill

`move-cloud-cells-to-local-storage` task 4, with the rehearsal evidence for
tasks 2.3, 2.4, 2.9, 2.10, and the planned move of 6.4 and 7.3. It needs privileged Docker, loop devices and `sudo`
for `losetup` and `modprobe`, so it runs on a GitHub runner: dispatch the
`Cloud rehearsal` workflow with `mode` set to `local-storage-drill`.

```
cd infra/cloud-rehearsal
uv run --frozen exomem-cloud-rehearsal local-storage-drill --report local-storage-drill-report.json
```

It runs a K3s server with embedded etcd and two agents, each with its own
loop-device `cells` volume group, and a third agent for the planned move.
TopoLVM, the snapshot controller, the cell
classes and cellctl come from one render of the platform chart with
`cellStorage.local.enabled`. The control database holds cellctl's fixture
schema, and cells are seeded as rows.

The checks run in order, each on the state the one before leaves:

1. **2.3:** three hourly snapshot backups of a serving cell on agent A.
2. **4.1 and 2.4:** one more write, then agent A and its disk are destroyed.
   The cell is relocated onto agent B from its last backup and accepted.
3. **4.2:** the backed-up cell started on an empty claim refuses to start.
4. **4.3:** a relocation's restore is interrupted. The cell stays down, the
   retained volumes do not change, and the retried restore serves.
5. **2.9:** the server is restored from an etcd snapshot older than a second
   cell, which is re-adopted by the runbook's steps.
6. **2.10:** a filler file beside the first cell's vault takes it past 80% use.
   Its next backup grows it online from 4 to 8 GiB, the drill's cap. Filled
   again, it stays at 8 GiB and cellctl raises `storage-growth-blocked`.
7. **6.4 and 7.3:** agent B is cordoned, a note is written to the first cell,
   and the cell is marked for a planned move. cellctl takes a stopped backup
   on agent B, retains the old volume and restores onto agent C. The cell
   serves there with the note, its row records the new volume, and it is
   accepted. The restore waits while only the cordoned agent B has a pool.

The report (`exomem-local-storage-drill-report-v1`) records each check's
evidence, the measured recovery point and recovery time, and the backup upload
times, each with its source. Exit 0 means every check passed, 1 a check
failed, and 2 the drill itself failed.

The agents share the runner's kernel, where device-mapper names are global,
so two `cells/pool0` pools cannot be active at once. Agent B therefore gets
its volume group only after agent A's disk is destroyed, as replacement
capacity. In check 7, agent C gets its volume group only after the move's
backup succeeded and agent B's pool was deactivated, with the second cell
stopped first. The report lists this and every other adaptation.

The drill does not move a cell between classes, as the migration from Hetzner
volumes (task 7.3) does: it has no Hetzner CSI driver, and its cellctl runs
with the local class as the domain. P3's coexistence configuration (task 7.7)
has the Hetzner class, on K3s's local-path provisioner, but no agent with a
local pool. That configuration with a storage-labelled agent and a move check
for a seeded Hetzner-class cell would rehearse the move between classes.

## Private-link rehearsal (k3s-link)

`move-cloud-cells-to-local-storage` tasks 6.5 (flannel MTU), 5.7 (agent-token
rotation) and 5.8 (client-CA rotation), `harden-k3s-credential-custody` task
4.1 (server-token rotation through token files), and `encrypt-cloud-pod-traffic` task
1.2 (the flannel backend switch and its rollback). It runs a K3s server with
embedded etcd and one agent, with no cell images. It
needs privileged Docker, `uvx` and the `wireguard` kernel module loaded; the
workflow loads it with `modprobe`. The harness itself needs no `sudo`, so it
also runs on a workstation. On a runner, dispatch the `Cloud k3s-link
rehearsal` workflow. A pull request runs it when the k3s
role's defaults, its flannel template, re-save helper or client-CA helper, the
K3s image pin, the ansible-core pin or this harness changes.

```
cd infra/cloud-rehearsal
uv run --frozen exomem-cloud-rehearsal k3s-link --report k3s-link-report.json
```

`--label` and `--image-label` add a `key=value` label to every container,
network and volume it creates, and to the image it builds. That image is
Alpine with `iputils-ping`, `openssl`, `busybox-extras`, `curl`, `tcpdump`,
`iproute2` and `wg`. It runs the ping pods, which also serve HTTP, and the k3s
role's client-CA helper, which the K3s image has no `openssl` for. The helper
runs in the server's network namespace, on the server's data volume and with
the server's own `k3s` binary. The 1.2 checks run `tcpdump`, `ip` and `wg` from
that image in a node's network namespace.

The pinned ansible-core renders the k3s role's flannel configuration for each
backend, and the values the checks expect, from the role's own template and
defaults. Those values include the role's token-file paths. The server and agent
configs bind mount root-only token files at those paths and carry no token value,
as the hardened role renders them. It uses the role's `k3s_flannel_mtu` once it is set. While it is unset, before the rollout
commit, the rehearsal uses the smallest dedicated link the role declares
(`k3s_vswitch_mtu`, `k3s_wireguard_mtu`), the value that commit sets. The run
stops before any node starts if the K3s image does not report the role's
`k3s_version`. The Docker network runs at the Hetzner Cloud network's 1450
bytes, and the agent lowers its interface to a vSwitch's 1400.

Each node container's first process is a shell that runs K3s. Before it starts
K3s, the shell moves itself out of the container's root cgroup, as K3s does
when it is the first process; cgroup v2 refuses the kubelet's cgroups
otherwise. The 5.7 and 5.8 checks restart K3s by restarting the container,
which also recreates the node's network namespace and pods. The 1.2 checks stop
and start K3s under that shell instead. The container, its network namespace
and its pods then outlive K3s, as they do on a host where systemd stops K3s
with `KillMode=process`. The switch and the rollback run the steps of the
role's handler that recreates the flannel device, with the role's device names,
but not Ansible itself. The inter-node firewall is not modelled; the role's
contract tests cover its rules.

The checks run in order. A failed 6.5 check blocks the later 6.5 and 1.2
checks. A failed 5.7 or 5.8 check blocks the later 5.8 checks. A failed 1.2
check blocks the later 1.2 checks. The 4.1 checks are appended after them but
build on no earlier check. The client-CA rotation runs on the agent
token that 5.7 rotates, as the runbook requires. The 1.2 checks run last, on
the cluster that 5.8 leaves, so the switch also restarts a server whose client
CA was rotated:

1. **6.5:** a ping with fragmentation forbidden crosses the agent's link at
   1400 bytes and fails at 1450, in both directions.
2. **6.5:** `flannel.1` and `FLANNEL_MTU` on both nodes equal the role's pod
   MTU, the values the role's handler asserts.
3. **6.5:** a pod on each node has `eth0` at the pod MTU, and a ping of that full
   size with fragmentation forbidden crosses the link both ways.
4. **5.7:** the server's agent token changes from A to B. The server restarts,
   then restarts again without the re-save. The check records whether the
   second restart stops on K3s's `newer than datastore` fatal. If it does, the
   check removes `server/cred/passwd` and starts the server, as the message
   directs.
5. **5.7:** the role's re-save helper leaves the server token file unchanged,
   and the server then restarts ready.
6. **5.7:** the supervisor answers `/v1-k3s/readyz` with 401 for token A and
   200 for token B, each presented alone.
7. **5.7:** the agent moves to token B, loses its kubelet client certificate,
   and restarts. It must get a new certificate and run its pod again. With
   its certificate it would rejoin on that alone.
8. **5.8:** the check copies the agent's kubelet client certificate, key and
   node password, which a lost disk holds. With them, three requests get 200.
   The API server returns the agent's own Node. The supervisor issues a
   kube-proxy certificate, and a kubelet certificate, which also needs the
   node password.
9. **5.8:** the role's client-CA helper loads a new client CA. The server
   restarts, then the agent as soon as the server is ready. The agent first
   loses its client keys, as the runbook directs for the host whose disk left
   custody. Both nodes must be Ready, the server must serve the CA the helper
   made, and the agent must hold it. The check records each restart's time to
   Ready.
10. **5.8:** the three requests of check 8 get 401 with the copied
    certificate. With the certificate the agent got after the rotation, on a
    new key, they get 200. Check 6 shows that the disk's agent token gets 401.
11. **5.8:** a new pod that the scheduler places on the agent runs, and
    `kubectl exec` reaches it through the agent's kubelet.
12. **1.2:** on VXLAN, the server's ping pod fetches a random marker from the
    agent's over HTTP while `tcpdump` captures on the agent's link. The capture
    must hold VXLAN packets and the marker in clear. A capture that cannot see
    the plaintext could not see a leak in check 15. The check times 20
    requests.
13. **1.2:** the switch to `wireguard-native`, by the runbook's steps, server
    first. Each node gets the role's WireGuard flannel configuration, and the
    server its `flannel-backend`. K3s stops in place, the node loses
    `flannel.1` and `flannel-wg`, and K3s starts. Each node must then run
    `flannel-wg` at the role's WireGuard pod MTU, with no `flannel.1`, on a
    renewed lease. Every Node's `flannel.alpha.coreos.com/backend-type` must
    read `wireguard`. Each `flannel-wg` must listen on the role's port, with
    the other node as its one peer. The ping pods must keep their containers:
    they still run at the VXLAN pod MTU, which is why the runbook restarts the
    workloads.
14. **1.2:** after the workload restart, a pod on each node has `eth0` at the
    WireGuard pod MTU, and a ping of that full size with fragmentation
    forbidden crosses the link both ways.
15. **1.2:** the capture of check 12, on WireGuard. It must hold flannel's
    WireGuard UDP and host-network traffic (ports 6443 and 10250) only: no
    VXLAN packet, no other packet and no marker. The check times 20 requests
    again; the report keeps both timings.
16. **1.2:** a WireGuard private link, as on a host outside the provider's
    network. A second, internal Docker network at the role's
    `k3s_wireguard_mtu` plus WireGuard's 80 bytes carries a `wgexomem`
    interface in each node's namespace, on the role's port and MTU. Policy
    routing sends every packet between the node addresses through it. Both
    WireGuard devices must listen in one namespace. A pod ping at the pod MTU
    with fragmentation forbidden must cross both layers both ways, and one a
    byte larger must be refused. A capture inside the private link must hold
    flannel's WireGuard packets and no fragment. The check removes the private
    link when it ends.
17. **1.2:** the rollback to VXLAN, by the same steps. Each node must run
    `flannel.1` at the VXLAN pod MTU with no `flannel-wg`, and every Node's
    annotation must read `vxlan`. After the workload restart, a full-size pod
    ping crosses the link both ways.
18. **4.1:** the role's server-token guard, taken from `validate.yml`, accepts
    the token the server runs.
19. **4.1:** the rotation script rotates the server token through the rehearsal
    transport; the token file is converged to it and the server starts ready.
    This catches a pinned K3s that ignores `token-file`, and a rotation
    transport that cannot rotate through the server's own binary and API.
20. **4.1:** the script's re-save step runs, the server starts again ready, and
    no `newer than datastore` fatal appears since that restart. This catches
    bootstrap data left unreadable by the rotated token.
21. **4.1:** the script's probe exits 0 with `old 401, new 200`, and the
    runner's independent probe sees the same for user `server`. This catches a
    rotation that leaves the old server token valid.
22. **4.1:** the guard refuses the stale v1 selection with its correction
    message and accepts v2, without printing either token. This catches a guard
    that compares the wrong value or leaks the tokens it handles.

The report (`exomem-k3s-link-rehearsal-report-v1`) records each check's
evidence and the rendered configuration. Its `cross_node_http_request`
measurement holds the request timings of checks 12 and 15. Both nodes share
one kernel and CPU, so it compares the backends on that runner only. Exit 0 means every check passed, 1
a check failed, and 2 the rehearsal itself failed.

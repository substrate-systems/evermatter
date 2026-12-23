# Design

## Context

See proposal.md for motivation. These current contracts constrain the design:

- `catalog_semantic_identity(vault_root)` includes the schema, parser, authoring contract and vault note-type registry. `cellctl` cannot compute this identity from an image alone.
- `rebuild_atomic` already builds detached catalogues and publishes under a cross-process lock. Its publication helpers treat the main file, `-wal` and `-shm` as one set.
- Freshness event histories belong to one process. `checkpoint_state` excludes that local history; `_reconcile_live` and `_heal_delta` handle ordinary restart drift.
- `decide.py` stops the cell before backup. Its backup deadline is 15 minutes; its stall bound is 30 minutes. Both start at the attempt's hold.
- RWO volumes permit pods on the same node. This build Job introduces the first read-write mount of the live claim beside a serving pod. Hourly backups read a snapshot clone; upgrade backups wait for the serving pod to release the claim.
- Attempts use `config.upgrade_concurrency_per_node`; each node has its own attempt limit.
- Admission forbids `nodeName` and `priorityClassName`. Export pack Jobs already use required pod affinity for shared placement.

## Goals / Non-Goals

**Goals:**

- Move the full parse outside the stop when a valid staged copy is ready.
- Preserve serving reads, forced attempt timing, attempt deadlines and cold-rebuild fallback.
- Adopt without mixing SQLite generations or accepting an invalid catalogue.

**Non-Goals:**

- Change catalogue identity, the custody channel or ordinary live publication.
- Accelerate the rebuild itself or warm-build tenant-locked cells.

## Decisions

### D1 — Adopt a staged copy over the whole live SQLite set

The build Job builds a detached catalogue beside `<state dir>/.lexical.sqlite`, using the existing unique `.building` family name, `.lexical.sqlite.rebuild-<uuid32>.tmp`. It writes the identity and scope checkpoints, folds the catalogue to one file, then renames it to `.lexical-staged-<identity-prefix>.sqlite`. Both names are anchored to the catalogue state directory; each includes its `-wal`, `-shm` and `-journal` sidecars. The filename supports discovery; adoption trusts only the stored identity.

Before opening the live catalogue, the booting cell validates a staged copy through an observational read-only connection. Validation checks schema currency, stored identity and checkpoint presence without enabling WAL. Under the publication lock, adoption uses `_replace_live_catalog` as its single install path. Add a source-owner parameter so this method accepts staged copies while retaining the identity-coordination scope that readers also take. Keep disposition, WAL folding or quarantine, and the move inside this method.

Healthy live sets fold before replacement. Missing mains with orphan sidecars and proven-corrupt sets use whole-set quarantine. Failed installation restores the prior set or keeps it isolated. An ordinary busy set makes adoption decline. A bare main-file rename is unsafe because a killed pod can leave a WAL that attaches to the replacement.

After adoption, `checkpoint_state` compares projected state across processes. `_reconcile_live` uses the ordinary restart walk and `_heal_delta` for changed rows. No process replays the build Job's event history. Unprovable drift can still cause a full rebuild, including a content change that preserves its timestamp. Building earlier increases this catch-up work, but the same restart path handles it correctly.

Reuse the existing SQLite publication and restart paths instead of adding a store or delta protocol. The custom additions are ownership of staged copies, boot selection and the build Job entrypoint. They require lifecycle and boundary tests. Publishing directly to the live path would expose the new identity to old code and trigger its repair worker. Building inside the serving pod cannot run the target parser.

### D2 — One quota slot with requests for steady progress and a memory limit below the node's available memory

The build Job's CPU limit matches the serving-sized value, currently 2 CPU, and covers the measured build peak. Its memory limit is 1536 MiB, lower than a cell's. Its requests cover the build's non-reclaimable memory with headroom and the CPU it needs for steady progress. Task 3.1's rehearsal showed that most of a build's memory is reclaimable page cache. The chart therefore requests 1 CPU and 256 MiB, which covers the non-reclaimable part with headroom. The first profile requested 1 GiB. The scheduler leaves such a build unplaced when a node has less than its request unreserved, and the cell then rebuilds while it is stopped. The namespace quota adds exactly one pod plus this profile's requests and limits, preserving ordinary Job headroom.

**Memory limit.** The limit is the most that a build can take from its node, and at most one build runs on a node. It must therefore be lower than the memory that the node has available while its cells serve. A whole cell's limit of 3 GiB, as in the first profile, can exceed that, and the kernel can then kill a serving cell. The operator checks the rule before raising the limit or adding cells to a node; cellctl does not enforce it. The kernel reclaims the build's page cache at the limit, so only non-reclaimable memory can end the build there.

**Unproven above the rehearsed size.** A serving process can need more than 1536 MiB for the first index build of a large vault (the chart's `memoryLimit` note and `bound-cell-memory`). The builder should need less, because it is a process of its own that writes one SQLite catalogue: it loads no server, embedding model, file watcher or derived-index drain. It still holds the path, signature and row key of every page, so its non-reclaimable memory grows with the vault. Task 3.1 rehearsed one vault size. Nothing proves that 1536 MiB is enough above it. Task 3.4 measures the non-reclaimable memory at two vault sizes, and builds one vault at a lowered limit that leaves it little page cache. A vault whose build needs close to 1536 MiB is too large for the rehearsal's time, so the size that the limit covers stays an extrapolation from those two.

**Timeout.** The build Job's timeout is 3000 s: the one-hour window less the default 10 force minutes. A longer one gives nothing, because the cell's own attempt ends the build when the force minutes begin. A build that needs more time therefore gives no benefit, and the cell rebuilds while it is stopped. A unit test keeps the timeout equal to that part of the window.

- 3000 s is an upper bound. A build gets less when it starts late, after another cell's build has left the node, and when its cell's next backup falls due. A cell on local storage is backed up every hour, 55 minutes after its last backup, so nearly every window there holds one due backup. That backup cancels a running build, and the build is not repeated in the window (D4). A build that takes D minutes is therefore lost in about D of 60 windows: a build of 5 minutes in about 5, one of 50 minutes in about 50. On local storage the build helps short builds and seldom long ones, until `automate-cloud-releases` task 6.3 lets a build finish beside the backup.
- A page scanner whose time grows with the square of a page's links or open brackets can make a build of a small vault pass any timeout. The scanners that a catalogue build uses are linear as part of this work, and task 3.4 builds over such pages.

**Placement.** The small request does not guarantee a node. A concurrent backup Job, for example another cell's, reserves its own requests and can still leave the build unplaced. The attempt then goes on without it (D4).

**A build at its limit.** The kernel kills it inside its own cgroup, and no other pod is a candidate.

- **It ends as failed.** The pod does not restart and the Job allows no retry (`restartPolicy: Never`, `backoffLimit: 0`). Cellctl takes the failure from the pod, because the Job's own status follows it. The attempt goes on, and D4's log line and alert report the lost build.
- **It is not repeated in the window.** The failed Job occupies the cell's build slot until cellctl deletes it, and the cancellation record names it from then on.
- **It leaves nothing to adopt.** The builder writes a temporary file and gives it the staged name only when the catalogue is complete. Boot validates every staged copy again and removes the temporary files.

**Memory pressure.** The limit bounds the build's share only; cells that grow at the same time can still exhaust a node. Then the kernel's OOM killer decides, not kubelet eviction: K3s sets hard eviction thresholds for disk only, which replaces the kubelet's memory default, and this platform adds none. The kernel kills the process with the highest sum of resident memory and `oom_score_adj` × RAM ÷ 1000. For a burstable container, the kubelet sets `oom_score_adj` to 1000 − 1000 × request ÷ RAM. The process furthest above its own request therefore dies first.

- The smaller request moves the build towards that place, never away from it. An OOM-killed build ends in a cold rebuild.
- It does not make the build the certain victim. A serving cell that is further above its own request than the build goes first. A lower priority class does not enter the score, and even a pod without requests gains only its former request.
- What bounds the risk is therefore what the build can hold: its limit. The kernel also reclaims page cache before it kills.

Platform `infra/helm/platform/templates/cellctl.yaml` quota admission rule 9 currently permits pod quotas 2 or 4, plus 5 with local storage. Update that rule to admit the extra slot: 5 without local storage and 6 with local storage.

Required pod affinity pins the build Job to its serving pod through `kubernetes.io/hostname`, following the export pack pattern. A local PV also constrains the node. Keep `nodeName` forbidden so the scheduler checks capacity. Keep `priorityClassName` forbidden: capacity requests avoid granting cellctl control over pod preemption. Insufficient capacity leaves the build Job pending until cancellation or timeout; the upgrade proceeds cold.

Attempts already use a per-node limit, but that limit does not count detached builds. Keep at most one build per node until shared accounting includes both workloads. A cell also gets at most one build Job. Raising every ordinary Job's ceiling would add unrelated capacity; the dedicated slot bounds this workload alone.

### D3 — Tenant-locked cells keep the cold rebuild

Skip every tenant-locked cell, including an unlocked tenant-locked cell. Custody binds replacement handover to the replacement instance's ephemeral key. It also allows backup and media Jobs to use the key channel. The optional build Job does not join that channel because another content-key consumer adds custody work for a latency optimization. This conservative skip changes no correctness; the replacement keeps today's cold rebuild. Non-running cells also skip the build Job. Builds run only in file mode. Store-mode cells keep their existing boot path. Until cellctl can observe vault mode, the narrow cell-side entrypoint exits successfully when the manifest records the vault-store requirement. This also skips an interrupted store transition without opening another SQLite store; its ordinary boot path settles the transition.

### D4 — Build before the attempt; cancel before the stop

For each rollout candidate, schedule the build Job when its upgrade window opens, subject to D2 and D3. The build Job computes the target identity and self-gates, so scheduling does not require cellctl to read the catalogue. The feature defaults off. Cellctl records the current Job name and the outcome `requested` before creating a Job. It clears the current Job name only after observing both the Job and its pods absent. With the flag off, it queries build inventory only while a current Job name remains. Historical outcomes add no dependency to later upgrades. These annotations record controller work; staged validation decides adoption. Canary and disabled-window rules still determine when attempts are due; an immediate attempt can have no build opportunity.

Builds follow the attempts' canary-first rule. A due backup, pending import or export, dirty row or changed render digest prevents or cancels a build. Cellctl persists cancelled target names for the current window before deleting their Jobs. The same target gets no further build in that window, including after controller restarts. Only applies that stop or replace the serving pod wait for build Job and pod absence. A build error affects only its cell; a failed fleet census delays serving replacements on nodes with a recorded current Job.

A running build Job has a pod Running, including image pull after binding to a node. Pending for node capacity is not running.

Before the final force minutes, count a running build Job as activity in the due rule, like an in-flight request. The force period retains its existing default of 10 minutes. When the build Job ends, ordinary request idleness determines whether the cell is due. Force minutes override build activity, so a running build Job cannot postpone the forced attempt.

With chart defaults, `is_due` makes an idle cell due about five seconds after its window opens. Counting build activity gives that idle cell time to finish its staged copy inside the window.

**A new build.** The pass that creates a build evaluates the due rule at once, before the scheduler has seen the pod. If only a bound build counted, every idle cell's attempt would start in that pass and cancel its own build. A build that no node has taken therefore counts as activity for 5 minutes after its creation. The scheduler places a build that fits within seconds; the rest of the grace lets a finished Job on the node free its capacity. The cell keeps serving meanwhile, so the grace costs only a later start: at most 5 minutes and one pass, and never past the force minutes. It applies to the cell's own attempt. Another cell's stop on the same node still cancels a waiting build. A pass whose build census fails also counts a recorded build as activity, so one failed read does not cancel a running build. A build that could not be created counts as none.

**A missed build.** An attempt goes on without a finished build. Cellctl cannot tell beforehand whether a release needs a new catalogue, because only the build Job compares the identities, so a refusal would also block harmless upgrades. Cellctl records one outcome, and logs each one except `succeeded` once per window:

| Outcome | The build |
|---|---|
| `succeeded` | ended by itself, with a staged copy or with nothing to do |
| `failed` | ended with an error, for example at its memory limit |
| `timed-out` | reached its timeout |
| `cut-short` | still ran when its own cell's attempt began |
| `unplaced` | was cancelled before a node took it |
| `slot-held` | was never created, because another cell's build held the node's one slot, or another cell's stop reserved the node |
| `cancelled` | still ran when a pause, target change, due backup, closed window or disabled flag ended it |
| `unavailable` | could not be created, or its Job disappeared before it ended |

A held slot does not defer the attempt: with no build of its own, an idle cell is due at once. A slot that comes free while the window is open still gets the build. A new upgrade starts with no outcome, so an earlier release's build is not reported again.

`cloud-catalogue-build-missed` fires on the existing alert route while a cell upgrades with any recorded outcome except `succeeded`, once the target's readiness answer has shown a catalogue rebuild (`automate-cloud-releases` D10). The rule names the one good outcome, so an outcome that is added later is not lost.

- The outcome alone cannot decide. An upgrade that needs no new catalogue mostly records `succeeded`, because its build compares the identities and exits, or nothing, when there was no build opportunity. It records `slot-held` or `unplaced` when its node had no room for that short build. Its target then shows no rebuild, apart from a short start-up catch-up, and nothing was lost.
- The alert starts when cellctl first reads the rebuild, not when the build is lost. The log line comes first.
- A short catch-up repair at the target's start can read as a rebuild and raise the alert for a harmless upgrade. A target whose answers cannot be read raises none.
- Two rebuilds raise none. One has no recorded outcome, because no build was ever requested: the canary, whose attempt starts at once, a tenant-locked cell, and a cell whose due backup or changed render digest kept its build from starting. The other has `succeeded`, but the target's start-up did not adopt the copy. `cloud-rollout-held` covers both only once the hold is older than 60 minutes, so a shorter rebuild raises nothing.

Before a serving stop or replacement, cancel every unfinished, unbound build targeting that node, including other cells' builds. Persist each cancellation in its own cell's window record before deletion. Wait until a later census shows no waiting builds on that node. Unknown inventory on that node also defers the stop. Bound builds on other cells keep their capacity and continue, including bound, terminating pods. A node without waiting builds adds no delay. When the serving pod is absent, use the cell's volume node.

Only cells with desired state `running` or `read_only` reserve their volume node against new builds. The pod node supplies the fallback when the volume node is unknown. A hold or pending start reserves that node only if it stops or replaces the serving pod. Hourly snapshot backups and snapshot-backup holds keep serving and do not reserve the node.

A new build makes its node's waiting inventory unknown for the rest of the pass. The stop defers once and records its upgrade hold. On the next pass, that hold prevents further builds on the node. A fresh build that bound keeps its capacity; one still waiting yields.

A census failure affects only known nodes with recorded current Jobs. A waiting build with no owner observation makes only its known node unknown. If its owner's StatefulSet is gone, delete the Job without writing a cancellation record.

When the cell becomes due, start its attempt with the existing hold clocks and deadlines. Delete any unfinished build Job and confirm its pods have ended before stopping the serving pod. Record the build outcome with the attempt. Boot may adopt any staged copy that passes D1 validation, including a complete staged copy published during cancellation.

The existing sequence remains stop → backup → recreate → adopt or rebuild. A timeout, pause, target change, due backup or closed window deletes an unfinished build Job; planned replacement waits for all build pods to end. A missing or invalid staged copy means a cold rebuild. Building inside the attempt would consume its backup and stall deadlines. Build activity changes only the idle due rule before the force minutes; it changes neither deadline.

### D5 — Locks prove liveness; file age does not

Use the existing interprocess lock primitive for one stable staged-build lock per cell. Hold it across startup cleanup, self-gates, building and staged publication; a contender declines without waiting. Keep its coordination file between contenders. This serializes build Jobs without holding the live publication lock during the parse.

`_RebuildTempLock` protects each unique temporary file throughout the build; it does not serialize build Jobs. The build Job uses the serving pod's uid and `TMPDIR=/data/scratch/tmp`, so both resolve locks on the shared volume. Startup cleanup checks `_RebuildTempLock.held()`, every SQLite family member's age and open connections, following the existing orphan sweep. WAL writes need not update the main file's timestamp. Age alone never proves that a build died.

Cellctl deletes the build Job and waits for its pods to end before stopping the serving pod. This orders planned replacements; a serving-pod crash can boot while a build Job still exists. The booting cell declines adoption while the staged-build lock is held. At boot, a released `_RebuildTempLock` suffices to remove a `.building` family without an age guard.

### D6 — Cleanup belongs to the build Job and booting cell

Under the staged-build lock, a starting build Job removes every completed staged copy except a valid copy of its own computed identity. It then exits successfully if that staged copy exists or the live identity matches. It removes abandoned `.building` families only through D5's startup liveness checks.

At boot, the cell removes every staged copy it did not adopt, including staged copies matching its own or the old live identity. It removes `.building` families with released `_RebuildTempLock` locks under D5's boot rule. `cellctl` neither reads identities nor sweeps files: it has no exec or filesystem channel. Build Job cancellation before the stop prevents a late publisher from leaving a duplicate after this cleanup.

The build Job may change only staged copies, `.building` families and their coordination locks on the shared volume. It must not initialize or migrate another store through target-image startup. Identity and schema reads must remain observational. This restriction covers all state, not only the live catalogue.

### D7 — Backups exclude staged copies and temporary families

Restic backs up `/data/vault` and `/data/host` (`infra/cellctl/src/cellctl/manifests.py:1244`). D1 defines the fixed family names. Anchor exclusions to each vault state directory under `/data/host/.local/state/exomem/state/`; they must never match `/data/vault`. Exclude `.lexical-staged-<identity-prefix>.sqlite` and `.lexical.sqlite.rebuild-<uuid32>.tmp`, with `-wal`, `-shm` and `-journal` sidecars. Apply these exclusions to every restic backup cellctl runs. These patterns describe runtime filenames, a closed set; they do not classify content. Keep the live catalogue and every unrelated backup input in scope.

## Risks / Trade-offs

- [Catch-up grows between build and boot] → reuse restart reconcile; accept a cold rebuild when reconcile cannot prove the drift.
- [Build memory could exhaust the node and end a serving cell] → keep the build's memory limit below the memory that the node has available while its cells serve; run at most one build per node; never bypass scheduling. Nothing chooses the build as the victim (D2).
- [A build needs more memory or time than its profile] → it ends alone, is logged and leaves nothing to adopt; the cell rebuilds while it is stopped, as without the build. Task 3.4 gives the figures to estimate where that begins for memory.
- [CPU contention slows serving reads] → use the upgrade window and bounded resources; measure contention in rehearsal.
- [Image pull and startup consume the pre-attempt window] → build activity defers idle attempts only before the force minutes. The per-node attempt limit still bounds rollout throughput.
- [Staged copies consume volume space] → retain only the current build Job's completed staged copy, then remove every unadopted staged copy at boot.
- [Temporary catalogues increase backup bytes during the stop] → exclude staged copies and `.building` families by fixed filename patterns.
- [Target startup changes another store] → use a narrow entrypoint and prove the rest of the shared volume stays unchanged.

- [Build activity reduces attempts per window hour] → attempts retain their per-node limit; include this throughput cost in rehearsal.

## Migration Plan

1. Ship the cell entrypoint, adoption and cleanup first; without scheduled build Jobs, the build path stays inert.
2. Ship scheduling, cancellation, admission and quota behind `cellctl.cataloguePrewarm`, default off; existing upgrades still rebuild cold.
3. Rehearse an identity change and cancellation on a disposable cluster; record adoption, unchanged state, resource peaks and stop times.
4. Before the platform upgrade that brings the 256 MiB request, the 1536 MiB limit and the 3000 s timeout to a fleet whose flag is on, complete task 3.4. The earlier rehearsal ran with another profile and does not cover this one. The barrier entry `catalogue-build-profile` (`automate-cloud-releases` D3) stops that upgrade until its operator confirms the task, or turns the flag off for the upgrade.
5. Enable the feature through the ordinary platform release; record real stop times for the parent change's measurement task.

Rollback disables the flag and cancels unfinished build Jobs. Old images ignore staged copies; new images adopt valid staged copies or discard them. No catalogue schema or custody change needs reversal. A rollback of the platform release itself follows `automate-cloud-releases` D10, Costs.

## Open Questions

- Rehearsal replaces the conservative resource estimate and sets the bounded build Job timeout. Neither value changes the attempt deadlines or scheduling decision. Answered 2026-11-16 from task 3.1's runs. D2 records the resulting profile: 1 CPU and 256 MiB requests (1 GiB at first), so a build fits beside serving cells more often, a 2 CPU limit for larger production vaults, and a memory limit of 1536 MiB (3 GiB at first), so a build cannot exhaust its node by itself. The timeout is 3000 s (1800 s at first), all of a window that a build can use. The rehearsed builds are far shorter; a build that needs more gives no benefit (D2).

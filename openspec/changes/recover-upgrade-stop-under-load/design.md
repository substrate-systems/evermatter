# Design

## Context

The supervisor pauses ingress, drains in-flight requests, stops the old worker, proves that it and its owned descendants exited, runs the offline migrator when one is declared, and then promotes the standby. One cutover deadline, created at the pause, bounds the drain, the stop and the migrator. The drain may use up to `DRAIN_SECONDS` of it.

`stop_owned_process` sends SIGTERM and polls for exit until the deadline that the caller sets. It never sends SIGKILL. When the stopping step times out, the failure path tries once more for a few seconds and then records the exit as unproven. The supervisor then waits in `recovery-required` until an operator runs `--resume`.

## Decisions

### D1. The cutover ends at the stop's first signal

The cutover budget bounds the pause, the drain, stream detachment and the compatibility check, up to the stop's first signal. Before that point, the upgrade can still be abandoned and admission returned to the serving worker, which is why the cutover budget exists. Past it, no worker serves, and each later step has a budget of its own.

### D2. The stop has its own escalating budget

The stopping step sends SIGTERM to the worker's process group and owned descendants. After `grace` seconds, it sends SIGKILL to the group and to each owned descendant that is still alive. It then waits up to `proof` seconds more for the exit proof. During that window it sends SIGKILL to each owned descendant it newly observes, such as a child forked during the kill sweep, and nothing more to a process it has already killed. It reaps adopted zombies as the stop loop does today.

- `grace` is what remains of the cutover at the stop's first signal, as today, but never less than a floor of 10 s, set by `EVERMATTER_UPGRADE_STOP_GRACE_SECONDS` (5 to 120).
- `proof` defaults to 60 s, set by `EVERMATTER_UPGRADE_STOP_PROOF_SECONDS` (10 to 600).
- A value outside its range logs one warning and uses the default. The sibling settings also fall back to their defaults; this one also warns. A typo in the environment file must not stop the service from starting.

Basis for the grace: after a short drain the stop keeps today's allowance. After a drain of its whole 30 s attempt, the 10 s floor ends at 40 s from the pause, within the 45 s queue timeout. A call that queued at the pause can then still be served by the promoted standby, but only when no migration is declared and the promotion takes under 5 s. A declared migration adds up to 15 s, and such a call can time out.

The kill is a backstop, not the fix for a slow shutdown. It fires only when the worker's background work outlasts the grace, which happens after a long drain on a loaded host. Each kill costs something. In file mode, the promoted worker runs a full lexical repair (D4) that competes with serving, and an unattended maintenance run waits until that repair ends. A store-mode worker records no such repair. Without the kill, the same upgrade ends in `recovery-required` with every request refused until a person resumes it, so the kill is the cheaper outcome. An operator who sees kills on a host can raise the floor, which trades a longer queue wait for fewer kills. The proof window is a setting for a host where the exit proof after SIGKILL lags under heavy I/O. No new mechanism measures how often the kill fires: the supervisor logs one warning per kill.

Ingress stays paused through the proof window. The queue timeout already bounds every queued call, and a call that is still queued when the standby is promoted is served.

The escalation is an argument of `stop_owned_process`, default off. Only the upgrade's stopping step passes it. That includes the stopping step that `--resume` repeats, which can target a retained failed candidate: it also sends SIGKILL after the grace. The in-place restart, the migrator stops, the standby discard, the store-default migration's stop and the supervisor's own shutdown keep SIGTERM only. The unit stop is sized against systemd's stop timeout, and a worker's clean stop there settles its stop-repair fallback and hands back its lease.

When the proof window ends without proof, the stopping step fails as today: the record keeps the exit unproven, and the operator resumes. A process that survives SIGKILL for a minute is a kernel or hardware problem that needs a person.

### D3. The migrator has its own budget

The held-upload cleanup and the offline migrator each get `MIGRATION_SECONDS` from the start of their own step, after the stop proves exit, not the cutover deadline's remainder. This also fixes the existing case where a long drain leaves the migrator only the remainder.

### D4. A hard kill is safe

- The supervisor refuses to run unless the unit has `KillMode=control-group` and `SendSIGKILL=yes`, so a hard kill of the worker is already a supported stop.
- The contract for a worker that exits outside a transition already covers a killed worker, and its end-to-end test kills a real worker with SIGKILL.
- No forwarded request is in flight at the first signal. The drain returns only when ingress is idle, and a drain that times out aborts the upgrade before any signal. So a kill never interrupts a forwarded mutation, and "Upgrades retain operation ownership" holds.
- A worker killed in its shutdown leaves its lease not handed back. The next worker on the same host takes it over at once. It also leaves its stop-repair fallback unsettled. In file mode, the next worker then runs the full lexical repair that the fallback records, as after a crash. A store-mode worker records no such fallback.

### D5. The polling deadline reads the supervisor's budgets

The supervisor reports its stop grace floor, proof window and migrator budget in `status`. `service_upgrade._transition_budget()` reads them there and adds them, so the client and the supervisor use one source, for manual and unattended runs alike. A status from an older supervisor that lacks the fields makes the client compute the budgets itself, as today, because the client can be newer than the supervisor it drives. The client's warm and cold-start budgets have the same gap today; they move to `status` in the same way.

The ingress reattach budget, not the cutover budget, bounds a detached stream's retries, in the code today. The canonical scenario "A stream survives promotion" said "within the cutover budget", which this change would make impossible, so this change corrects that scenario in the canonical spec to name the reattach budget.

### D6. Unchanged rules move into their own requirements

Only one sentence of "A stopped worker's replacement is awaited under the cold-start budget" changes: the cutover no longer bounds the migrator. A MODIFIED block must restate the whole requirement, and its full text exceeds the strict gate's 500-character limit for a requirement in a change. So the delta keeps the requirement's first paragraph and all its scenarios, and moves each other paragraph into its own ADDED requirement, restated without change. Four ADDED requirements restate existing rules: the cheap failures, the silent replacement, the handoff record and the wait records. Each has a scenario that the retained scenarios do not cover. Four ADDED requirements are new: the cutover's end, the stop's escalation, its settings and the non-escalation of other stops. The polling requirement changes the deadline's terms.

## Alternatives

- **Fail, then watch for a late exit and resume.** A self-resume skips the steps that the operator's resume runs after the switch (manifest, CLI sync, sidecar build, canary), and it must also handle an operator's concurrent resume, the supervisor's shutdown and its restart. A proof window inside the stopping step completes the original transition, so the polling client finishes the post-switch steps and writes a true report.
- **Only a longer SIGTERM wait.** It costs queued calls and does not end a worker that ignores SIGTERM.

## Risks

- **A kill during shutdown.** Derived rows that the worker had not written are derived again from their intents. In file mode, the next worker may run one lexical repair.
- **A longer `stopping` phase.** Status shows `stopping` for up to `grace + proof`. Queued calls stay bounded by the queue timeout.

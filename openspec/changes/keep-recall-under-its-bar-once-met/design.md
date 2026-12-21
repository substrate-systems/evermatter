## Context

The request latency contract (`src/evermatter/request_latency_contract.json`) declares two one-second bars for the core reads:
- `activation-live-warm` covers the activation leaf;
- `programme-public-warm` covers every MCP operation.

Nothing measures either bar on a served service. The installed canary checks availability with one sample.

The nightly `recall-latency-paired` job (`scripts/recall_latency_gate.py`) compares a head tree with the latest release on one runner. It times `ask_memory` in process. It compares per-case medians, so a tail regression on a few calls is hidden. Both arms run the head checkout's own harness, profile, cases and contract, so a pull request can change the instrument that judges it.

The release cut (`scripts/release_cuts.py`) runs four times a day. `qualify()` already starts an acceptance gate beside the Full run, reruns an unsettled result up to `ACCEPTANCE_RUNS` times, and raises only on a final failure. `annotate_release` writes the result on the release page.

## Goals / Non-Goals

**Goals:**
- Time the six core read doors as clients reach them, on a served service.
- Report every night.
- Arm a refusal per door the first time the installed service meets that door's bar, so that the door cannot regress past it.
- Make the refusal independent of runner speed. A slow runner must never refuse a release.

**Non-Goals:**
- Making the reads fast. Other changes do that, and this series measures them.
- Gating pull requests. CI load stays where it is.
- Defending against a deliberate rewrite of the release workflow. Review covers that (see Risks).

## Decisions

### D1. Six doors over HTTP, with a harness that imports nothing from evermatter

The series starts a served service for each arm, warms it and times these doors:
- `recall_context` over MCP with a turn from a fixed turn set;
- the hook's per-prompt session fetch. The series runs the candidate's hook script as a client does: its `main()` reads the hook JSON from stdin, and the series times the whole call. The script runs with an extended session budget, so the series sees latency past the hook's cut-off;
- `search_memory` over MCP;
- `read_page` over MCP;
- `bootstrap` over MCP;
- `query_records` over MCP, on the reference vault's Records collections.

A run may set the served service's read engine, `EVERMATTER_READ_ENGINE` (`off`, `shadow` or `on`), on both arms. Unset means the service default. Each verdict records the setting, so one instrument measures both read engines. Each sample keeps the door wall time, the filter and the receipt as top-level fields when the service returns them.

The harness reaches the service through HTTP, the CLI and the hook script only. It imports nothing from `evermatter`. An internal refactor therefore cannot break an armed harness; only a change to a public interface can. The harness reuses the release extraction, runtime preparation, CPU pinning and arm alternation of `scripts/recall_latency_gate.py`.

A writer saves pages through the public write commands during the run, at a rate that the profile declares. The verdict reports the share of timed reads that followed a write.

The reference vault extends `governed-reference`. It adds skills, Records collections with rows, marked pages and domain profiles with repository goals, all through the public write commands, so the store routing and release paths are the real ones. The counts are a declared generic shape. The domains and project keys that the profiles name are the exception: no public command writes them, so the harness writes them into the vault's schema files before the service starts, as an owner edits them.

The rejected alternative extends `tests/test_latency_gate.py` in process. It skips transport, store routing and the hook's request shape, and it passes today while served recall misses the bar.

### D2. A paired tail test on one runner

Each run interleaves two arms on one runner: the reference (the armed release for that door, or the latest release before arming) and the candidate. For each door, T is the reference arm's own p95 in that run. The hook door uses the latency of its fetch.

- `missed`: the candidate's share of calls above T × 1.1 is at least twice the reference's share above T, and a one-sided two-proportion test rejects equality at 0.95.
- `met`: the samples reach the profile's minimum and `missed` does not hold.
- `unknown`: too few samples, a failed start or an instrument fault.

T comes from the reference arm on the same runner, so a slow runner slows both arms and cannot produce `missed`. A tail regression, where a few calls become very slow, raises the share above T. A ratio of medians would hide it. The 1.1 factor keeps the margin of the existing paired method.

The verdict also states each arm's absolute p95 against the door's bar, for information only.

### D3. The armed instrument judges

When a door arms, the arm workflow creates the tag `recall-ratchet/<door>` on the arming release's commit. For that door, every later cut runs the harness, profile, cases, bars and hook budget constant from the tag, and takes only the service and the hook script from the candidate. A pull request that edits the bars, profile or harness therefore changes nothing until a re-arm.

When a door arms, every armed door whose live bar still holds moves to the same release, so one run has one reference arm. A door whose live bar no longer holds keeps its own tag. Its extra reference arm is counted in the cost (D8).

The "release tags" ruleset protects `refs/tags/recall-ratchet/*` in the same way as `refs/tags/v*`: only the release App can create, move or delete a tag. `extract_release` reads the tree with `git archive`, so the ratchet reads no release asset and needs no immutable releases. Immutable releases would block the assets that release automation uploads after it publishes.

### D4. Refuse only on a confirmed `missed`

The check runs in `qualify()` beside `gate_acceptance` and starts beside the Full run.
- It reruns `unknown` up to `ACCEPTANCE_RUNS` times.
- It reruns a first `missed` once, and refuses only when the rerun also says `missed`. The refusal names the door, both shares and T.
- It reuses a verdict only when the verdict is `met` for the same pair of candidate tree and armed tag. It never reuses `missed` or `unknown`.
- A final `unknown` does not refuse. `annotate_release` writes "recall latency unverified for <door>" on the release page.

The nightly opens or updates one issue labelled `recall-ratchet` when a door reports `unknown` three nights in a row. The issue states the door and the outcome only.

What the refusal prevents: a release that makes an armed door slower in its tail. Its cost when it fires wrongly is a delayed release until the owner overrides it (D6). The confirming rerun and the runner-relative T keep that rare.

### D5. Each door arms on its own live bar

A maintainer dispatches `recall-ratchet-arm` with the door, the release tag and the outcome of the installed summary (D7). The workflow creates the tag only when these hold:
- the series on that release gave a run that was not `unknown`, which records the reference;
- the dispatch states that the installed service met the door's live bar over at least 24 hours:
  - `recall_context`: `activation-live-warm`, and `programme-public-warm` for that operation;
  - `search_memory`, `read_page`, `bootstrap` and `query_records`: `programme-public-warm` for that operation;
  - the hook door: the hook's per-prompt fetch was ready within its budget on at least 95% of prompts, read from the hook's own outcomes.

The live numbers stay with the owner. The dispatch carries only the outcome. The arm workflow runs in the `latency-ratchet` environment.

A harness-only re-arm moves a door's tag to a new commit and keeps its bars. It needs no live condition. It is the remedy when a public interface change breaks an armed harness.

### D6. The owner decides overrides

Re-arming a door, a harness-only re-arm and a one-cut override all run in the `latency-ratchet` environment, which requires the owner's approval. The override is a release controller input, `recall_override_reason`, for one cut. The release page then states that the release shipped above an armed door's bar, with the reason. The next cut faces the ratchet again.

This gate needs a person because shipping above the bar, or moving it, is the owner's product decision. When it fires wrongly, it costs one approval.

### D7. The installed summary reports

The installed canary gains a daily summary for the six doors: each door's p95 and sample count from the service's own retained calls, and the hook's ready share from the hook's own outcome log. It reports and never gates, because the release that it measures has already shipped. The summary stays on the owner's machine.

### D8. Cost

Each door runs as its own job. The profile sizes each door's sample count so that call time × arms × samples fits the job timeout. After a door arms, each arm needs at least 200 samples, which the tail test needs to detect a doubled share above T. The cut runs the series only when no `met` verdict exists for its pair of tree and tag, and `pick_source` prefers a tree that has one. The workflow header records the per-door minutes measured on CI runners.

### D9. Calibration

Before any door can arm, the series must reproduce, on the current release, the ranking of stages that the installed service shows, not only its misses. A series that cannot show the slow stages measures the wrong vault. The comparison is private evidence. The change states only the outcome.

## Risks / Trade-offs

- **A pull request can weaken the refusal.** `qualify()` and the workflows live in the tree that the cut judges, and main requires no review approvals. A job on main in the `release` environment can also reach the App key that moves a tag. The arm workflow is the only code that writes the tags, but that is a convention, not a guard. The mitigation is review: every review brief for this code treats a weakening of the ratchet as blocking.
- **Interface drift.** A change to a public interface can make an armed harness fail to start, which gives `unknown`. The three-night issue and the harness-only re-arm bound this.
- **CI load.** The nightly adds one job per door. The cut adds them only for a tree with no reusable verdict.

## Migration Plan

1. Ship the series, the reference vault, the verdicts, the refusal code, the arm workflow and the canary summary. No tag exists, so nothing refuses.
2. Protect the tag namespace and create the `latency-ratchet` environment.
3. Calibrate.
4. Arm each door when its live bar holds.

Rollback: delete a door's tag through the arm workflow. The refusal then has nothing to enforce for that door. No stored data changes.

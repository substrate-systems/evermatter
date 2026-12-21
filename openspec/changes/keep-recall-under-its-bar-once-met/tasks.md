## 1. Reference vault and door series

- [x] 1.1 Extend the reference profile with skills, Records collections with rows, marked pages, domain profiles with repository goals and a writer rate, as generic counts; verify that the generator creates them through the public write commands.
- [x] 1.2 Build the door harness: start and warm a served service per arm, time the six doors over HTTP, with a read engine option recorded in each verdict, run the hook script through its entry point with an extended budget, interleave writes; verify that the harness imports nothing from `evermatter`.
- [x] 1.3 Write the per-door verdict document with the tail test (T, both shares, the 1.1 factor, the two-proportion test), CPU, waiting and spans; verify `met`, `missed` and `unknown` on recorded samples, including a uniform slowdown of both arms (never `missed`) and a tail-only regression (`missed`).
- [x] 1.4 Make `tests/test_latency_gate.py` read its ceilings from the contract instead of copying them.

## 2. Nightly report

- [ ] 2.1 Add one job per door to `latency-measurements.yml`, report-only, sized to its timeout, with the measured runner minutes in the header comment; verify one dispatched run on main uploads six verdicts.
- [x] 2.2 Open or update one `recall-ratchet` issue after three consecutive `unknown` nights for a door; verify with recorded verdicts.
- [ ] 2.3 Calibrate on the current release: the series reproduces the live stage ranking and misses; record the comparison as private evidence.

## 3. Release ratchet

- [x] 3.1 Add the per-door check to `qualify()` beside `gate_acceptance`, with the armed tag's instrument, the reruns, `met`-only reuse and the release-page note for `unknown`; verify the scenarios of the spec with recorded verdicts and tags.
- [x] 3.2 Add `recall-ratchet-arm.yml` in the `latency-ratchet` environment: arm, move armed doors, harness-only re-arm, delete; verify on a test tag namespace.
- [x] 3.3 Add the `recall_override_reason` controller input with its release-page note; verify that the next cut faces the ratchet again.
- [x] 3.4 Protect `refs/tags/recall-ratchet/*` in the "release tags" ruleset and create the `latency-ratchet` environment with the owner as required reviewer.
- [x] 3.5 Update `AGENTS.md` and the workflow header comments to state the one release refusal that latency now has.

## 4. Installed summary

- [ ] 4.1 Add the daily six-door summary and the hook ready share to the installed canary; verify on the installed service that it reports and does nothing else.

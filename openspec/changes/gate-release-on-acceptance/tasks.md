## 1. Acceptance run

- [x] 1.1 Add a run-wide spend cap to the incidents runner. It refuses a journey session once the counted spend reaches it, and counts unknown spend.
- [x] 1.2 Record a fault class on each journey step: provider, own quota, timeout or harness.
- [x] 1.3 Let the OpenAI actor play a journey's armed save fault, for runs outside the gate.
- [x] 1.4 Add the acceptance run: each opted-in journey once under one cap, and the public evidence.
- [x] 1.5 Add `acceptance.yml` with one credential in its own environment, the cap and one evidence artifact.

## 2. Release gate

- [x] 2.1 Read acceptance evidence by workflow identity, artifact name and digest for the exact source.
- [x] 2.2 Settle each journey over the runs of the source, and rerun while one is not settled.
- [x] 2.3 Start the run from the cut, wait for its evidence, and state the result on the release page.
- [x] 2.4 Test each decision on fixture artifacts.
- [x] 2.5 Document how to clear a cut that acceptance stopped.

## 3. Rollout

- [ ] 3.1 After a release contains the workflow, set up the environment, the ruleset and the secret as `docs/release.md` says.
- [ ] 3.2 Dispatch `acceptance.yml` on `main` once. Confirm that every journey was graded, that no journey reached the cap, and the public artifact's content.
- [ ] 3.3 Dispatch it on `main`, one run at a time, until ten runs have graded every journey. Go on only when no journey failed in more than two of them; otherwise fix the journey or the product first.
- [ ] 3.4 Set `RELEASE_ACCEPTANCE` to `on`.
- [ ] 3.5 Play each journey in `cases/capability-journeys.json` ten times. Opt in each one that failed in no more than two, and set the run's cap from the spend those plays measured.

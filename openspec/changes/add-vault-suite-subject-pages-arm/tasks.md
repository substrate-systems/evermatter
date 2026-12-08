## 1. Specification

- [x] 1.1 Write the proposal and the delta. Validate strictly with the CI-pinned OpenSpec.

## 2. Harness

- [x] 2.1 Add the digest-addressed subject-page build: the choosing pass, batched build passes and a conditional final repair pass on a prepared copy, through the suite's session machinery.
- [x] 2.2 Restrict the builder to read-only tools plus `create_note`, strip outcome-suite variables from its environment, and refuse when `create_note` is absent or an existing note changed.
- [x] 2.3 Enforce the size cap after the final convergence with store-consistent removals, recording removals and refusing when strictly more than a quarter of pages are removed.
- [x] 2.4 Publish a finished build as `pages/<digest>`, check the configured digest when arm `W` prepares, copy the golden copy once and reuse it for every run id.
- [x] 2.5 Add post-hoc `compare` and planning `mde` commands; keep measurement runs single-arm and record the smallest worthwhile effect.
- [x] 2.6 Report per-case subject-page coverage: decisive-reference links and opened subject pages.
- [x] 2.7 Test on a generated vault with fake builder sessions: frozen input publication and tamper refusal, tool filtering, existing-note refusal, cap removal and refusal, final-pass behaviour, comparison and MDE output, report coverage, byte-identical frozen input and real-environment blindness.
- [ ] 2.8 Prove on a real store-mode copy that removing an over-cap page leaves it absent from the active vault and the store, and that a further convergence changes nothing.

## 3. Evidence

- [ ] 3.1 Once the step-2 product fixes are in and the suite's family is released, run arm `W` and a fresh arm `S` on the same commit outside this repository, pair their finished reports with `compare`, and record the result.

## 1. Specification

- [x] 1.1 Write the proposal and the delta. Validate strictly with the CI-pinned OpenSpec.

## 2. Harness

- [ ] 2.1 Add the subject-page build: the choosing pass, the build passes and the final check pass, on a prepared copy of the frozen vault, through the suite's session machinery and governed non-destructive write tools.
- [ ] 2.2 Enforce the size cap and record pages, trims, refusals, sessions, cost and the chosen subjects in the build record.
- [ ] 2.3 Add arm `W` to the arms table, prepared from the build, and reuse the build on resume.
- [ ] 2.4 Report the minimum detectable effect, the case-by-case `W`-`S` comparison and "not shown" for a null result.
- [ ] 2.5 Test on a generated vault with a fake builder: arm `S`'s copy unchanged, the builder blind to cases, an oversized page refused, a resumed run reusing its build and refusing other settings.

## 3. Evidence

- [ ] 3.1 Run arm `W` beside arm `S` on the frozen copy once the suite's family is released, outside this repository, and record the result.

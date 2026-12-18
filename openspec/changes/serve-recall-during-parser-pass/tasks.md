## 1. Serve answer reads during a parser pass

- [x] 1.1 Classify every parser check as an answer read or a decision read, with a one-line comment at each site. Mark the read entry points as answer reads.
- [x] 1.2 Record parser-stale parents apart from other incompleteness. Leave out their units, keep page hits and mark the answer partial.
- [x] 1.3 Report unit filters, unit lookups, unit-edge totals and semantic counts as partial or unknown during a pass.
- [x] 1.4 Add the pass's progress to the registry notice figures and the `parser_pass` degraded marker.

## 2. Readiness

- [x] 2.1 Add `retrieval.parser_pass` to `/health/ready` and the progress figures to store-mode status.
- [x] 2.2 Make the unattended upgrade print a running pass and finish.

## 3. Pass cost

- [x] 3.1 Reuse the resident resolver across registry-pass batches. Check resolver builds and catalogue counts across batches. Prove that the worker sees an intervening commit.

## 4. Proof and delivery

- [x] 4.1 Outcome test on a real store with a pass halfway and a stale unit row that differs from the current parse. Cover search, recall, filters, counts, a restricted caller, decision reads and readiness, then the finished pass.
- [x] 4.2 Update the existing tests that asserted the refusal.
- [x] 4.3 Check that an agent answers and mentions incomplete results on recall turns against a store partway through a pass.
- [ ] 4.4 Verify a running pass on a disposable store or at the next parser upgrade. After installation, check readiness, recall and the canary.
- [x] 4.5 Serve through a pass that also raises the owner schema, above a declared floor. Test both sides of the floor.

## 1. Governed append review

- [ ] 1.1 Recheck the higher-priority write, availability, integrity, and recall repairs. Start product work after their landing evidence is recorded.
- [ ] 1.2 Add an MCP regression with two seeded notes. Prove blind exact and paraphrased repeats leave one unit, and a refinement after reading adds one unit.
- [ ] 1.3 Bind the proof to the complete unit read's snapshot. Force a change between the existing two reads and verify no mismatched proof. Check stale, write-hash, partial-view, and cross-note inputs.
- [ ] 1.4 Preserve queued and committed receipts. Verify queued no-save settlement, separate confirmation identity, and replay of the original committed observation.
- [ ] 1.5 Update public tool guidance and add a user note. Verify the refusal tells the caller how to read and compare the note's units.

## 2. Verify the outcome

- [ ] 2.1 Run the MCP regression against the built artifact in a disposable vault. Exercise a concurrent append and an invalid proof.
- [ ] 2.2 Compare the real public append and unit read before and after at the stated load, with the same synthetic store. Record the timings and response sizes.
- [ ] 2.3 Check one subscription-backed draw per arm on the duplicate and refinement cases. Use the current guide as control and independently settle the expected outcomes.

## Workflow follow-up

- Release after scoped verification, exact-patch review, and green CI. Verify the built release in a disposable vault.
- Sync and archive once the code and non-optional checks have shipped.

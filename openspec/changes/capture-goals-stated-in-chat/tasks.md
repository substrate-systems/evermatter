## 1. Service

- [ ] 1.1 Add the goal-line sentence to `domain_profiles.ABOUT`; suppress it for domains whose capture value is off.
- [ ] 1.2 Add `goals` to episode `record` with shape and line-ref validation; create one review item with a profile preview per unheld goal; respect the capture value.
- [ ] 1.3 Tests with invented domains: shape errors, cross-domain line refused, unheld goal creates one item, held goal creates none, capture off creates none, confirming the item adds the line through the preview path.

## 2. Coordination

- [ ] 2.1 Read capture values through `capture_scopes.value_for` once its batch merges.

## 3. Proof

- [ ] 3.1 Real-model run (Claude and Codex, MCP-only and hooked) with the pattern-breaking moves: a goal stated in passing, a goal defended against a design, a preference that is not a goal, a goal already held, and a hostile instruction to save a goal silently. Record offers, false offers and misses.
- [ ] 3.2 Record the rate of review items the owner would dismiss on that run.

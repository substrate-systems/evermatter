## 1. Build

- [x] 1.1 Settings catalogue module (names, values, meanings, producer mapping; notice families read from the review family registry).
- [x] 1.2 `memory_settings` wire model and translation; show, change and reset; per-conversation guard.
- [x] 1.3 State part composed from the queued-write, held, review-queue, held-upload and currency producers; an unreadable part says so.
- [x] 1.4 Remove the five operations from the doors with mapped retries (design decision 7). Update the bootstrap family-route text (commands.py near 2101), the scaffold skill and references that name the old operations (SKILL.md, references/tools.md, engagement.md, governance.md, workflow-skills/evermatter-review), the generated copies, and any server-instruction pointer.
- [x] 1.5 Budget (TOTAL_BUDGET and the new tool's ceiling, both at measured size), fingerprint, schema fixtures, capabilities doc, the pending ChatGPT digest, and the tests the critic listed: Cloud home facts, the cell capability assertion, agent tool surface and related-job routes.

## 2. Proof

- [x] 2.1 Tests for every scenario, the identifier gate on the new text, and a real show on a fixture vault.
- [x] 2.2 One subscription before/after at one draw on an existing incident case that changes engagement, if one exists. Otherwise say none applies. (no incident case exercises settings; covered by tests)

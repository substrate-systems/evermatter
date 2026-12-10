## 1. Precondition

- [x] 1.1 Workflow test through the MCP door, in file and store mode: `add_observation` on an existing page with a newly wikilinked name returns `undeclared_referents` with the `create-entity` route

## 2. Teach linking and creation

- [x] 2.1 Put the sentence in one constant in `semantic_authoring`; read it into the listed `add_observation.text` and `create_note.content` descriptions and the leaf `content` descriptions; record the schema budget raise
- [x] 2.2 Replace the test pin that excludes the observe path with a check that both listed schemas carry the sentence
- [x] 2.3 Add guidance for the effective capture setting to the `undeclared_referents` block and its compact projection
- [x] 2.4 Fix the "recurring" wording in `mutation-results.md`, regenerate the packaged copies, and extend the phrase check to the remaining wording

## 3. Measurement

- [x] 3.1 Record the run below in the eval-runs collection
- [ ] 3.2 Establish the evidence for each baseline. For link coverage, use an authorised random sample of 50 public-surface writes, page state at write time, and blind labelling. For Entity creation, use evidence that joins each offer and subsequent creation to the same write. Record any missing measure as unknown.

- [ ] 3.3 Four weeks after release, compare the available measures to their thresholds. Reopen if either is below its threshold. Record the decision as deferred if either remains unknown and neither calls for reopening.

## 4. Proof (development round; a `claude -p` client with only the MCP tools stands in for a hookless chat client)

- [x] 4.1 Four invented situations with varied wording (two through `add_observation`, two through `create_note`), each with a passing-mention twin; main against the branch; 3 repeats; record per hop: name wikilinked, block received, Entity created with a fitting type
- [x] 4.2 Pass line, set before the run: on the introducing cases, paired per case and repeat (12 runs per arm), the branch's gain in Entity creation over main has a 95% interval above zero, and the branch creates no Entity on any twin. Otherwise the schema sentence and the block sentence leave this batch before merge, and the change stays open with that run as its evidence
- [x] 4.3 Before merge, rerun 4.1 under the 4.2 pass line on the revised wording (no entity type list; the block says leave the name open instead of dismiss), also counting links to names that are no identity on the twin cases, and record it in the eval-runs collection. Run 2026-12-10 on the revised wording: pass line held; recorded in the eval-runs collection as teach-linking-b1-r2.

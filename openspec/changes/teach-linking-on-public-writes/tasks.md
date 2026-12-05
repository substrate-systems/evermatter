## 1. Precondition

- [x] 1.1 Workflow test through the MCP door, in file and store mode: `add_observation` on an existing page with a newly wikilinked name returns `undeclared_referents` with the `create-entity` route

## 2. Teach linking and creation

- [x] 2.1 Put the sentence in one constant in `semantic_authoring`; read it into the listed `add_observation.text` and `create_note.content` descriptions and the leaf `body` descriptions; record the schema budget raise
- [x] 2.2 Replace the test pin that excludes the observe path with a check that both listed schemas carry the sentence
- [x] 2.3 Add the fixed guidance sentence to the `undeclared_referents` block and its compact projection
- [x] 2.4 Fix the "recurring" wording in `mutation-results.md`, regenerate the packaged copies, and extend the phrase check to the remaining wording

## 3. Measurement

- [ ] 3.1 Record the run below in the eval-runs collection
- [ ] 3.2 Record the baselines of both reopen measures: the share of public-surface writes that wikilink a new name they introduce, and the share of offered `undeclared_referents` names that an Entity creation from the same write follows

## 4. Proof (development round; a `claude -p` client with only the MCP tools stands in for a hookless chat client)

- [ ] 4.1 Four invented situations with varied wording (two through `add_observation`, two through `create_note`), each with a passing-mention twin; main against the branch; 3 repeats; record per hop: name wikilinked, block received, Entity created with a fitting type
- [ ] 4.2 Pass line, set before the run: on the introducing cases the branch creates the Entities in more runs than main (paired per case and repeat, 12 runs per arm), and on the twins the branch creates none. When the branch is no better than main, the schema sentence and the block sentence leave this batch before merge, and the change stays open with that run as its evidence

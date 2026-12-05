## 1. Precondition

- [x] 1.1 Workflow test through the MCP door, in file and store mode: `add_observation` on an existing page with a newly wikilinked name returns `undeclared_referents` with the `create-entity` route

## 2. Teach linking and creation

- [x] 2.1 Put the sentence in one constant in `semantic_authoring`; read it into the listed `add_observation.text` and `create_note.content` descriptions and the leaf `body` descriptions; record the schema budget raise
- [x] 2.2 Replace the test pin that excludes the observe path with a check that both listed schemas carry the sentence
- [x] 2.3 Add the fixed guidance sentence to the `undeclared_referents` block and its compact projection
- [x] 2.4 Fix the "recurring" wording in `mutation-results.md`, regenerate the packaged copies, and extend the phrase check to the remaining wording

## 3. Measurement

- [ ] 3.1 Record the run below in the eval-runs collection
- [ ] 3.2 Record the baseline share of offered `undeclared_referents` names that an Entity creation from the same write follows

## 4. Proof (development round; a `claude -p` client with only the MCP tools stands in for a hookless chat client)

- [ ] 4.1 Four invented situations with varied wording (two through `add_observation`, two through `create_note`), each with a passing-mention twin; main against the branch; 3 repeats; record per hop: name wikilinked, block received, Entity created with a fitting type
- [ ] 4.2 Pass line, set before the run: Entity creation on the introducing cases right on every repeat for the branch, and no Entity on any twin. Any other result counts as no change; the change then ships only the schema and block text, and the yield measure in 3.2 decides whether to reopen a declared-mentions argument

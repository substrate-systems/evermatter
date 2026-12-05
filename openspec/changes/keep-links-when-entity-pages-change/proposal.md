## Why

Two entity-page writes lose links or work today.

- `create_entity` refuses the whole creation when one `connections` entry names another entity page. The agent loses the entity, not only the untyped link, and must start again.
- A page that changes kind across folders, such as a profile note that should be a person entity, has no single operation. The documented path is to create the page in the new folder and retire the old one. The new page gets a new identity, and every link to the old page keeps pointing at the retired path.

## What Changes

- `create_entity` saves the entity when a `connections` entry names another entity page. It leaves that entry out of the page, so the page holds no untyped relation. The response names each left-out entry, the specific relations that fit the pair, and the edit that adds the chosen one.
- `files.move` takes `fields`: the frontmatter values that change with the move, such as `type: entity` and `entity_type: person`. The move checks the page under its new fields at its new path, so a page can change kind across folders in one call. The page keeps its identity, and every link to it is rewritten as in any move. A preview refuses what the commit refuses.
- The remediation for a page whose kind does not fit its folder names that one call instead of create-then-retire.

## Decisions

- **Leave out, do not refuse.** The relation barrier still keeps every untyped relation between two entities out of the vault. Refusing the whole creation enforced that at the cost of the entity itself. Leaving out only the untyped entry keeps the same guarantee and loses nothing else. The response lists the left-out entry first, so an agent cannot read the save as complete.
- **Retype inside move, not a new operation.** A move already keeps identity, rewrites inbound links and rolls the rewrites back together. A page that changes kind across folders is a move whose destination rule depends on its new fields. Adding the fields to the move keeps one obvious operation and reuses that machinery.

## Impact

- Code: `link.py` (entity creation), `move_file.py` and `semantic_writes.py` (move preflight with changed fields), `semantic_contract.py` (remediation text), the `manage_memory` `files.move` argument schema and its generated docs.
- Specs: `markdown-relations` (Bare connections state no relation), `semantic-write-contract` (new requirement).
- No stored data changes. A vault keeps its pages as they are.

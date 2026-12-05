## 1. Entity creation leaves out a bare entity connection

- [ ] 1.1 `create_entity` creates the entity when a `connections` entry names another entity page, leaves that entry out, and lists it first in the response with the relations that fit the pair and the edit that adds one.
- [ ] 1.2 A test creates a person with a bare connection to another person and checks that the page exists, holds no link to that person, and that the response names the entry and its options.

## 2. A page changes kind in one move

- [ ] 2.1 `files.move` takes `fields`; the move judges the page under them at the new path and keeps its identity.
- [ ] 2.2 Links to the moved page are rewritten as in any move, and roll back with it.
- [ ] 2.3 The preview refuses every move its commit refuses, with `fields` and without.
- [ ] 2.4 The remediation for a page whose kind does not fit its folder names `files.move` with `fields`.
- [ ] 2.5 Tests: a profile note moved to the people folder as a person entity keeps its identity and its inbound link; the same move without `fields` is refused alike at preview and commit; refused `fields` move nothing.

## 3. Proof and delivery

- [ ] 3.1 Regenerate the tool schema docs and plugin copies that carry the `files.move` arguments.
- [ ] 3.2 A real-model check, one draw per case: an agent told to file a profile note as a person uses one `files.move` with `fields`; an agent whose bare entity connection was left out adds the typed relation from the response. Record the run in the eval-runs collection.

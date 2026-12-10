## Why

A client with no hook and no skill sees only the listed tool schemas and the tool results. When the user introduces a new person with a role at an organisation, such a client can save only an observation line and make no Entity, at any engagement level, until the user asks.

Two gaps reach that client:

- The listed `add_observation` and `create_note` schemas say nothing about named identities. The canonical requirement "The write surface teaches linking" names only the `remember` and `replace_memory` leaf commands, which a public-surface client never sees. The leaf `remember` command already carries the sentence; the listed MCP tools do not.
- When a write newly wikilinks a name with no page, the `undeclared_referents` block offers the `create-entity` route but no sentence saying when to take it. The `entity_candidate` block carries such a sentence. The only text that says when to act is a skill reference that a hookless client never loads.

## What Changes

- The listed `add_observation.text` and `create_note.content` descriptions carry one shared sentence: wikilink each identity the text names, even with no page yet, and when the text is about one that has no page, resolve it and create its Entity, as the capture setting allows. The leaf `content` descriptions read the same constant. The sentence names no entity type, because the types live in the vocabulary registry. The qualifier is meant to keep the `light` level, which captures only when asked, from creating Entities unprompted; no run has measured that.
- The `undeclared_referents` block carries one fixed guidance sentence: resolve each name first, create the Entity when it is stable and central or recurring, and otherwise leave the name open. It never says to dismiss a name, because a dismissal mutes that name on every page, including a later mention that would make it recurring.
- The shipped operations reference stops limiting Entity creation to a recurring name, and the existing phrase check covers its remaining wording.

This reverses one decision of the archived `capture-identities-at-write-time` change, which kept the observe path out of the schema carriers. A case reported on 2026-12-05 is on exactly that path.

## Non-goals

- No new argument on `add_observation` (a declared `mentions` or `referents` list). Neither shape has been measured against wikilinks: one was dropped before measurement, the other stopped after one inconclusive round. It is reopened when either measure stays low over the 4 weeks after release: the share of public-surface writes introducing a name with no page that wikilink it, counted by a blind model judge on a sample, since the server never reads prose (below one half), or the share of names offered in `undeclared_referents` blocks that an Entity creation from the same write follows (below one third). Neither has been measured yet; task 3.2 records the baselines and task 3.3 decides at the end of the 4 weeks.
- No change to the refusal for an unresolved relationship end. Nothing shows the 2026-12-05 agent used `links`, and the same refusal covers a missing unit fragment, where "create an Entity" would be wrong.
- The server never reads prose to find names, and never chooses an entity type.

## Impact

- `src/evermatter/semantic_authoring.py` (the shared sentence), `src/evermatter/public_tools.py` (two descriptions), `src/evermatter/capture_sweep.py` (the block's guidance), `_scaffold/_Schema/references/mutation-results.md` and its packaged copies.
- The listed schema grows by about 390 bytes in total; the schema budget test records it. The block grows by one sentence, only on writes that carry it.
- Proof: a development round on real models, labelled as a proxy for a hookless chat client (tasks 4.1 and 4.2, and the rerun on the revised wording, task 4.3, before merge).

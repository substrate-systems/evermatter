## Why

A client with no hook and no skill sees only the listed tool schemas and the tool results. When the user introduces a new person with a role at an organisation, such a client can save only an observation line and make no Entity, at any engagement level, until the user asks.

Two gaps reach that client:

- The listed `add_observation` and `create_note` schemas say nothing about named identities. The canonical requirement "The write surface teaches linking" names only the `remember` and `replace_memory` leaf commands, which a public-surface client never sees. The leaf `remember` command already carries the sentence; the listed MCP tools do not.
- When a write newly wikilinks a name with no page, the `undeclared_referents` block offers the `create-entity` route but no sentence saying when to take it. The `entity_candidate` block carries such a sentence. The only text that says when to act is a skill reference that a hookless client never loads.

## What Changes

- The listed `add_observation.text` and `create_note.content` descriptions carry one shared sentence: wikilink each identity the text names, even with no page yet, and when the text is about one that has no page, resolve it and create its Entity, as the capture setting allows. The leaf `content` descriptions read the same constant. The sentence names no entity type, because the types live in the vocabulary registry. The qualifier is meant to keep the `light` level, which captures only when asked, from creating Entities unprompted; no run has measured that.
- The `undeclared_referents` block tells the client to resolve each name first. For a stable identity that is central to the text or recurring, the effective capture setting tells the client to create the Entity or offer the save and stop. Other names stay open, so a later mention can still offer them.
- The shipped operations reference stops limiting Entity creation to a recurring name, and the existing phrase check covers its remaining wording.

This reverses one decision of the archived `capture-identities-at-write-time` change, which kept the observe path out of the schema carriers. A case reported on 2026-12-05 is on exactly that path.

## Non-goals

- No new argument on `add_observation`. Two declared-list designs remain deferred. The four-week decision uses two measures where evidence exists: the share of introductions that link a name without a page (reopen below one half), and the share of offered names followed by an Entity creation from the same write (reopen below one third). The first needs an authorised sample and the page state at the time of each write. The second needs evidence that attributes each response offer and subsequent creation to its write. First-surfaced stamps count unique signals. Leave each measure unknown until its evidence is available.
- No change to the refusal for an unresolved relationship end. Nothing shows the 2026-12-05 agent used `links`, and the same refusal covers a missing unit fragment, where "create an Entity" would be wrong.
- The server never reads prose to find names, and never chooses an entity type.

## Impact

- `src/evermatter/semantic_authoring.py` (the shared sentence), `src/evermatter/public_tools.py` (two descriptions), `src/evermatter/capture_sweep.py` (the block's guidance), `_scaffold/_Schema/references/mutation-results.md` and its packaged copies.
- The schema budget test records the added description bytes. The guidance reaches only writes that carry the block.
- Proof: a development round on real models, labelled as a proxy for a hookless chat client (tasks 4.1 and 4.2, and the rerun on the revised wording, task 4.3, before merge).

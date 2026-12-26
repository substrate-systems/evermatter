## Why

A person tells an assistant that one firm supplies another, that someone works at a company, or that two people are siblings. The save keeps the sentence, and the names become plain links. A later question about the relationship itself, such as "who works here?", then finds nothing, because no stored link says what the relationship is.

The authoring rule already asks for a typed relation in the same turn ("A relation stated in passing is recorded"). Only the skill and the hooks carry it. A client that sees only the listed tools never reads it: `add_observation` says that it adds one line, and its example sets `links` without the `kind` that such a link needs.

The same client also drops who observed a thing. "I read that the shop closed" becomes "the shop closed", which turns one person's observation into a fact.

## What Changes

- The listed `add_observation` description says to store a stated, definite relationship between two resolved Entities in the same call: look up the registered key and direction, keep the full statement as the text, and pass the relation in `links` with `kind`. Denied and uncertain relationships stay in the text only.
- The description says to keep uncertainty and to add no exclusion or instruction that the person did not state.
- The listed `add_observation.text` description says to keep who saw, read, heard or did a thing, with one contrasting example.
- The example call carries the `kind` that its link needs, so a client that copies it gets a call that commits.
- The schema budget test records the added bytes.

## Non-goals

- No new argument, tool, or server inference. The server never reads prose to find a relationship.
- No change to which relations are registered, to the acceptance of queued suggestions, or to what an exact relation filter matches. One stored direction is enough: a client that needs the other wording asks the registry for the inverse.
- No rewrite of saved pages.

## Impact

- Code: `src/evermatter/public_tools.py`; the schema budget; the generated schemas and packages.
- Specs: `relation-vocabulary-evolution`.
- Proof: fresh clients with only the MCP tools save ten invented statements each, with the change and without it, in three draws scored blind against an independent key. The change ships only when every draw keeps the full statement in all ten saves, stores at least nine of ten relationships with the right key and direction, and stores no wrong one.

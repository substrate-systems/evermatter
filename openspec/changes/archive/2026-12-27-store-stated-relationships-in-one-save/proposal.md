## Why

A person tells an assistant that one firm supplies another, that someone works at a company, or that two people are siblings. The save keeps the sentence, and the names become plain links. A later question about the relationship itself, such as "who works here?", then finds nothing, because no stored link says what the relationship is.

The authoring rule already asks for a typed relation in the same turn ("A relation stated in passing is recorded"). Only the skill and the hooks carry it. A client that sees only the listed tools never reads it: `add_observation` says that it adds one line, and its example sets `links` without the `kind` that such a link needs.

The same client also drops who observed a thing. "I read that the shop closed" becomes "the shop closed", which turns one person's observation into a fact.

## What Changes

- The listed `add_observation` description says to store a stated, definite relationship between two resolved Entities in the same call: look up the registered key and direction, write on the relation's subject, keep the full statement as the text, and pass the relation in `links` with `kind`. A relationship that has ended carries `until`: the stated date, month or year or, with none stated, `<=` and the day on which the person said so. Each relationship gets its own call, because `until` ends the whole claim. A page that the person names for the text gets its own save, without the link. Denied and uncertain relationships stay in the text only.
- The description says to keep uncertainty and to add no exclusion or instruction that the person did not state.
- The listed `add_observation.text` description says to keep who saw, read, heard or did a thing when that is stated, with one contrasting example.
- The example call, which `read_instructions` serves and the tool list does not, carries the `kind` that its link needs, so a client that copies it gets a call that commits.
- `until` accepts a past end that is known to less than the day, wherever an observation is added or edited: a year (`2015`), a month (`2015-03`) or a day that it ended by (`<=2015-03-31`). The claim keeps the date with the matching `until_precision`, so "left this year" ends the relationship at once. A period or limit that has not come yet is refused, because it would hide what still holds.
- The skill's write table names `add_observation` for Entity pages.
- The schema budget test records the added bytes.

## Non-goals

- No new argument, tool, or server inference. The server never reads prose to find a relationship.
- No change to which relations are registered, to the acceptance of queued suggestions, or to what an exact relation filter matches. One stored direction is enough: a client that needs the other wording asks the registry for the inverse.
- No rewrite of saved pages.
- No separate precision argument on the listed tool, and no month or year alone for `as_of`.
- No change to an older claim that states the same relationship as current. A client that saves the end leaves that claim as it is, as today; closing it is later work.

## Impact

- Code: `src/evermatter/public_tools.py`; `observe_memory.py` and `date_precision.py` for the month or year; the schema budget; the generated schemas and packages.
- Specs: `relation-vocabulary-evolution`, `command-surface`, `markdown-relations`.
- Proof: fresh clients with only the MCP tools save ten invented statements each, with the change and without it, in three draws scored blind against an independent key. The target is that every draw keeps the full statement in all ten saves, stores at least nine of ten relationships with the right key and direction, and stores no wrong one. A missed target is reported as later work; the change is held only when it loses or falsifies something that the current version saves rightly.

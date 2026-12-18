## Why

An observation must be found through what it concerns, whatever note holds it. Recall missed such observations in an incident on 2026-12-18. An observation held in a note about another subject was not served through the things it named.

Evermatter already treats a unit as an object: it has a reference, its own search lane and typed relations on rich units. But a unit does not record what it concerns in a form any reader can look up:

- A `[[link]]` inside a unit's text gives only a page-level edge. The graph forgets which unit holds the link.
- A derived name mention keeps one edge per Entity per page, from the first unit that names it. A second unit that names the same Entity gets none.
- No index answers "which units concern this person". The only reverse lookups are page-grained.
- A link to a thing that has no page yet records nothing reusable.
- A compact unit cannot keep its own source citation: the citation lifts to the page.
- No unit records when memory first held it.

Time has the same shape. A recall lead loses the currency its note declares, and a capture that records a change in the world does not retire the older fact in a form the system can read.

## What changes

**Representation.** This change does not move storage, and it does not add a unit record.

- Each `[[link]]` inside a unit's text becomes a subject of that unit, recorded at unit grain. The page-level edge stays.
- Name mentions are also recorded per unit, in the new subject rows only. The existing one-per-page `mentions` edge keeps its meaning.
- A typed relation from a rich unit to a page is a subject of that unit too.
- A new derived table, `graph_unit_subjects`, records each unit's subjects. It is indexed by subject. A subject that has no page is keyed by its normalised name, so a page created later picks up the units that already name it.
- One read, `units_concerning(subject)`, returns the units that concern a page, through its title and every alias. Current units come first, and a superseded unit is labelled with its successor. Each unit carries its origin and the caller's egress rules.
- A compact unit may cite a Source, a passage key included. The citation stays on the unit and still lifts to the page.
- Each unit reports `known_since`: when memory first held it, with the source of that time. The writer never authors it.
- Rich units take a governed `observed_at` key with precision.

**Time, phase 1.**

- A recall lead and a search hit carry their status, their newest authored date and their history.
- The capture skill teaches three outcomes: a change in the world closes the old unit, a correction keeps what was believed, and a plan retires nothing.
- `add-activation-temporal-currency` runs its last task and is archived.
- A Source gains a publication time only if the review case fails.

**Out of scope.**

- Retrieval and ranking over the subject index, and the regression evaluation, belong to the recall-accuracy programme.
- Store mode as the default stays with `make-vault-store-canonical`.
- An independent unit UUID stays gated by `close-memory-loop` task 3.17.

## Impact

- **Specs.** `epistemic-graph`, `semantic-unit-retrieval`, `semantic-write-contract`, `semantic-unit-language`, `markdown-relations` and `context-activation`.
- **Code.** `epistemic_graph` (subject rows, schema), `name_mentions` (the per-unit walk), a reader beside `unit_corrections`, `observe_memory` and `semantic_writes` (compact source citations), `semantic_index` and `compiled_history` (`known_since`), the governed unit keys, `working_set` and `find` (lead currency labels), and the capture skill text in `_scaffold/_Schema`.
- **Migration.** The graph rows rebuild once. Units are not re-embedded.
- **Neighbours.**
  - `extend-anchored-unit-identity`: its non-goals hold.
  - `close-memory-loop` 3.17.
  - `resolve-relation-fragment-targets`.
  - `add-sensed-epistemic-model` 8.4 and 9.1: same-referent judgement.
  - `type-units-with-several-categories`: categories and `unit_has`.
  - `add-activation-temporal-currency`: adopted and archived here.

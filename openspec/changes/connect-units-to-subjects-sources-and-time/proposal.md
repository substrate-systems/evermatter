## Why

An observation must be found through what it concerns, whatever note holds it. Recall missed such observations in an incident on 2026-12-18. An observation held in a note about another subject was not served through the things it named.

Evermatter already treats a unit as an object: it has a reference, its own search lane and typed relations on rich units. But a unit does not record what it concerns in a form any reader can look up:

- A `[[link]]` inside a unit's text gives only a page-level edge. The graph forgets which unit holds the link.
- A derived name mention keeps one edge per Entity per page, from the first unit that names it. A second unit that names the same Entity gets none.
- No index answers "which units concern this person". The only reverse lookups are page-grained.
- A link to a thing that has no page yet records nothing reusable.
- A compact unit cannot keep its own source citation: the citation lifts to the page.
- A write that names a unit by its full reference is refused, and so is an Entity created with the fields the skill teaches.

Time has the same shape. A recall lead loses the currency its note declares, and a capture that records a change in the world does not retire the older fact in a form the system can read.

## What changes

**Representation.** This change does not move storage, and it does not add a unit record.

- **Subjects.** Each `[[link]]` inside a unit's text, each typed relation from a rich unit to a page, and each Entity name the unit's text names become subjects of that unit. Each is recorded at unit grain, labelled by origin. The page-level `links_to` and `mentions` edges keep their meaning.
- **`graph_unit_subjects`.** A new derived table holds those subjects, indexed by subject. Each row also carries the unit's currency and dates. A link to a thing that has no page is kept by name, so a page created later finds it.
- **`units_concerning(subject)`.** One indexed read returns every unit that concerns a page, through its title and aliases, whichever note holds the unit:
  - current units come first, then units closed by `until`, then superseded units;
  - each superseded unit carries its successor;
  - each unit carries its dates and its source citations;
  - a withheld unit is absent without a trace;
  - partial coverage is stated.
- **`read_page(part="about")`.** Agents get this read through `read_page`.
- **Source citations.** A compact unit that is given a source citation becomes a rich unit and keeps the citation as its own relation, a declared passage key included. The citation still lifts to the page.
- **Write fixes.** Two write refusals that blocked the incident are fixed:
  - `observe_memory` accepts a full unit reference where it took only a short id;
  - `create_note` accepts the Entity fields that the skill documents.

**Time, phase 1.**

- A recall lead and a search hit carry their status, their newest authored date and their history. These are labels only; ranking does not change.
- The capture skill teaches three outcomes: a change in the world closes the old unit, a correction keeps what was believed, and a plan retires nothing.
- `add-activation-temporal-currency` runs its last task and is archived.

**Out of scope.**

- Retrieval and ranking over the subject index, and the regression evaluation, belong to the recall-accuracy programme.
- Store mode as the default stays with `make-vault-store-canonical`.
- An independent unit UUID stays gated by `close-memory-loop` task 3.17.
- When memory first held a unit, and when its source observed it, belong to the phase-2 change on time.

## Impact

- **Specs.** `epistemic-graph`, `semantic-unit-retrieval`, `semantic-write-contract`, `semantic-unit-language` and `context-activation`.
- **Code.** `epistemic_graph` (subject rows, schema), `name_mentions` (the per-unit walk), a reader beside `unit_corrections`, `observe_memory` and `semantic_writes` (compact source citations), `public_tools` (the Entity fields), `read_page` (`about`), `working_set` and `find` (lead currency labels), and the capture skill text in `_scaffold/_Schema`.
- **Migration.** The graph rows rebuild once, on owner version 16 after `type-units-with-several-categories` takes 15. Units are not re-embedded.
- **Neighbours.**
  - `extend-anchored-unit-identity`: its non-goals hold.
  - `close-memory-loop` 3.17.
  - `resolve-relation-fragment-targets`.
  - `add-sensed-epistemic-model` 8.4 and 9.1: same-referent judgement.
  - `type-units-with-several-categories`: categories and `unit_has`.
  - `add-activation-temporal-currency`: adopted and archived here.

## Why

An observation must be found through what it concerns, whatever note holds it. Recall missed such observations in an incident on 2026-12-18. An observation held in a note about another subject was not served through the things it named.

Evermatter already treats a unit as an object: it has a reference, its own search lane and typed relations on rich units. But a unit does not record what it concerns in a form any reader can look up:

- A `[[link]]` inside a unit's text gives only a page-level edge. The graph forgets which unit holds the link.
- A derived name mention keeps one edge per Entity per page, from the first unit that names it. A second unit that names the same Entity gets none.
- No index answers "which units concern this person". The only reverse lookups are page-grained.
- A link to a thing that has no page yet records nothing reusable.
- A write that names a unit by its full reference is refused. A note write that passes an Entity field is refused without pointing to the operation that creates an Entity.

Time has the same shape. A recall lead loses the currency its note declares, and a capture that records a change in the world does not retire the older fact in a form the system can read.

## What changes

**Representation.** This change does not move storage, and it does not add a unit record.

- **Subjects.** Each `[[link]]` inside a unit's text, each authored unit relation to a page other than a citation, and each Entity name the unit's text names become subjects of that unit. Each is recorded at unit grain, labelled by origin. The page-level `links_to` and `mentions` edges keep their meaning.
- **`graph_unit_subjects`.** A new derived table indexes text links and names. The existing typed edges gain an index for the same read. Neither index decides currency. A link to a thing that has no page is kept by name, so a page created later finds it.
- **`units_concerning(subject)`.** One indexed read returns every unit that concerns a page, through its title and aliases, whichever note holds the unit:
  - each unit carries the working set's own currency answers for it: its lifecycle class (live, pending, superseded, retired or abandoned), whether it is history, and its successor when superseded;
  - each unit carries its dates and its source, at the grain it exists;
  - callers who cannot list unit references get the same unavailable result as for the units of one page;
  - partial coverage is stated.
- **`read_page(part="about")`.** Agents get this read through `read_page`.
- **Write fix.** A `create_note` refusal of an Entity field names the operation that creates an Entity. The `observe_memory` fix that accepts a full unit reference belongs to the uploads-and-saves programme; this change depends on it.
- **Category choice.** Observation tools show agents the shipped category keys and explain when to select several.

**Time, phase 1.**

- A recall lead whose note is superseded or archived says so, as search hits already do. This is a label only: it carries no date, and ranking does not change.
- The capture skill distinguishes a change in the world from a correction or a plan.
- Agents can preview and record the old unit's last day through `edit_note`. Both unit reads show the dates and their precision.
- `add-activation-temporal-currency` runs its last task and is archived.

**Out of scope.**

- Retrieval and ranking over the subject index, and the regression evaluation, belong to the recall-accuracy programme.
- Store mode as the default stays with `make-vault-store-canonical`.
- An independent unit UUID stays gated by `close-memory-loop` task 3.17.
- When memory first held a unit, and when its source observed it, belong to the phase-2 change on time.

## Impact

- **Specs.** `epistemic-graph`, `semantic-unit-retrieval`, `semantic-write-contract`, `context-activation` and `agent-bootstrap-contract`.
- **Code.** `epistemic_graph` (subject rows, schema), `name_mentions` (the per-unit walk), a reader beside `unit_corrections`, `public_tools` (the Entity refusal, categories and dates), `observe_memory` (date edits and reads), `read_page` (`about`), `working_set` and `find` (the superseded label), and the capture skill text in `_scaffold/_Schema`.
- **Migration.** The graph rows rebuild once, on owner version 16 after `type-units-with-several-categories` takes 15. Units are not re-embedded.
- **Neighbours.**
  - `extend-anchored-unit-identity`: its non-goals hold.
  - `close-memory-loop` 3.17.
  - `resolve-relation-fragment-targets`.
  - `add-sensed-epistemic-model` 8.4 and 9.1: same-referent judgement.
  - `type-units-with-several-categories`: categories and `unit_has`.
  - `add-activation-temporal-currency`: adopted and archived here.

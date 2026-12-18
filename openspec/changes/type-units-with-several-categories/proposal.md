## Why

A semantic unit has exactly one category today. One statement often means two things at once: "Every export is encrypted at rest" is a requirement and a constraint. The parser rejects `- [requirement, constraint] …`, so writers must pick one meaning or duplicate the line. A duplicate line splits one claim into two units that can drift apart, and a single pick hides the second meaning from every reader that asks for it: filters, role lanes, positions and review queues.

Categories are already registry data with closed traits, so code can act on what a category means without knowing its name. What is missing is the plural, and a way for an agent to read what a category means when it meets one. A profile line marked `[goal]` reaches an agent today as bare text, with no category, so the agent cannot tell a goal from a preference.

## What Changes

- **A unit may carry several categories.** Compact `- [requirement, constraint] text`, rich `category: requirement, constraint`. The order is the author's, and the first category is the unit's primary category. A repeated category is refused by name.
- **The primary keeps the existing single fields.** `category_raw`, `category_key` and `category` keep their meaning and wire shape, and a new ordered `categories` list carries every category. A reader that needs one label keeps reading the primary.
- **Readers that ask "does this unit mean X" read every category.** Traits are the union over the unit's kind and all its categories. Filters on `unit.category`, role lanes, positions, standing rules, contradiction review, curation and census counts match any of a unit's categories. The design lists every reader with its ruling.
- **Identity stays stable for existing units.** The identity signature carries the full category list only when a unit has two or more, so no existing unit changes its reference. A change to any category of an anonymous unit is a semantic edit and changes its reference, as a content edit does. An anchored unit keeps its reference.
- **Category definitions are served on demand.** The `schema.inspect` read for `categories` returns each entry's `description` and `teach`, and a vault entry may set `teach`. Served profile lines carry their categories, and the profile block carries one short definition per category it uses. Bootstrap does not grow.
- **The shipped pack gains `goal`.** It has a definition and no new trait.
- **Writes accept a list.** `add_observation` and `observe_memory` accept a category string or a list of strings, and validation rejects every list that commit rejects.
- **Name branches become trait reads.** `artifact_role_review.py` stops testing the category names behind `procedure` and `outcome` and reads traits instead, and two question readers read the `question` trait. The `synthesis` name test has no trait and stays reported debt.
- **Migration.** The lexical schema version and the store's owner schema both bump, and a rederive pass fills a new `unit_categories` table. Until it finishes, a reader that needs every category answers `partial` and names the pass, never an exact miss.

## Impact

- Specs: `semantic-unit-language` (grammar, unified units, identity, category governance, the category set, the trait union, on-demand definitions), `structured-retrieval-filters` (category filters over the set), `semantic-write-contract` (list writes), `domain-profiles` (served lines carry categories).
- Code: `semantic_units.py`, `unit_rows.py`, `lexstore.py`, `epistemic_graph.py`, `structured_filters.py`, `positions.py`, `working_set.py`, `context_task.py`, `artifact_role_review.py`, `domain_profiles.py`, `memory_schema.py`, `observe_memory.py`, `public_tools.py`, the shipped category pack, and the scaffold skill's capture guidance.
- Neighbours:
  - `serve-standing-rules` adds the `standing` trait. Its readers get the trait union through the same registry call once both changes merge, and that change should merge first.
  - `show-existing-observations-before-append` gates appends on a category read. An append to any of a unit's categories reads that category, and an update keeps the author's order.
- Users see `[a, b]` accepted, and every category of a unit found by search and review.

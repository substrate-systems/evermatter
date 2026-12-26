## Why

A semantic unit has exactly one category today. One statement often means two things at once: "Every export is encrypted at rest" is a requirement and a constraint. The parser does not read `- [requirement, constraint] …` as a unit, so writers must pick one meaning or duplicate the line. A duplicate splits one claim into two units that can drift apart. A single pick hides the second meaning from every reader that asks for it: filters, role lanes, positions and review queues.

Categories are already registry data with closed traits, so code can act on what a category means without knowing its name. Two things are missing: the plural, and a way for an agent to read what a category means, and which skill applies to it, when it meets one. A profile line written `- [goal] …` reaches an agent today as bare text with no category, so the agent cannot tell a goal from a preference.

## What Changes

- **A unit may carry several categories.**
  - Compact form: `- [requirement, constraint] text`. Rich form: `category: requirement, constraint`.
  - The order is the author's, and the first category is the unit's primary category.
  - A repeated category is refused by name.
- **The primary keeps the existing single fields.** `category_raw`, `category_key` and `category` keep their meaning and wire type. A unit with two or more categories also returns an ordered `categories` list.
- **Readers that ask "does this unit mean X" read every category.** Readers classify units by traits from the kind and all categories. The kind alone governs the structure and permitted metadata. Filters on `unit.category`, role lanes, positions, curation and census counts match any of a unit's categories. The design gives every reader a ruling.
- **Single-category filters keep their results.** On `unit.category` and `unit.category_key`, `$eq`, `$in` and `$ne` test the unit's set of categories, and `$contains` stays a substring test on each category.
- **Unedited units keep their identity.**
  - A unit that parses today with one valid category keeps its reference.
  - A change to any category of an anonymous unit is a semantic edit and changes its reference, as a content edit does. An anchored unit keeps its reference.
- **Definitions and skills are served on demand.**
  - Category entries may set `teach` and `skill`, which `schema.inspect` returns for `categories`.
  - Served profile lines carry their categories, and the profile block carries a short definition per category it uses, inside its existing budget.
  - Bootstrap does not grow.
- **The shipped pack gains `goal`**, and shipped `question` gains the existing `question` trait, so two question readers stop testing category names.
- **Goals share the preferences role.** Eligible goals compete for space in the working set and can prompt a profile review.
- **Writes accept a list.** `add_observation` and `observe_memory` accept a category string or a list of strings, and validation rejects every list that commit rejects. A category edit preserves omitted evidence and attribution when the text and kind stay the same.
- **Migration rides the parser pass.**
  - The parser version rises, and in store mode the owner schema gains a unit-categories version.
  - The existing parser-pass rules serve answers while every page is read again. Pages the pass has not reached are page hits, never exact misses.
  - The pass embeds every unit again, as earlier parser releases did.

## Impact

- Specs:
  - `semantic-unit-language`: grammar, unified units, identity, category governance, the category set, partial reads, the trait union, on-demand definitions, and the kind-behaviour sentence of "Kinds and verdicts have one registry source";
  - `structured-retrieval-filters`: category filters over the set;
  - `semantic-write-contract`: list writes and preservation of evidence on category edits;
  - `domain-profiles`: served lines carry categories.
  - `portable-category-authoring` takes core keys and aliases from the shipped category pack.
- Code:
  - parsing and storage: `semantic_units.py`, `semantic_index.py`, `unit_rows.py`, `lexstore.py`, `epistemic_graph.py`, `vault_store/rederive.py`;
  - readers: `structured_filters.py`, `positions.py`, `working_set.py`, `context_task.py`, `audit.py`, `session_units.py`, `domain_profiles.py`, `recall_summary.py`, `memory_schema.py`, `governance/egress.py`;
  - writes: `observe_memory.py`, `public_tools.py`;
  - vocabulary: `vocabulary/registry.py` and the shipped category pack;
  - clients: the retrieve-nudge hook (source in `plugins/claude-code`, cloud copies generated) and the scaffold skill's capture guidance;
  - proof: the latency suite's synthetic vault.
- Neighbours:
  - `serve-standing-rules` adds the `standing` trait and leaves positions out of its block. Its reader switches to the trait union with this change.
  - `show-existing-observations-before-append` owns the proposed read requirement for appends. An append that names several categories needs a read of each populated one.
- Users see `[a, b]` accepted, and find a unit under every category it carries. Bracketed comma lists of plain labels, such as `- [Alice, Bob] met`, now become units.

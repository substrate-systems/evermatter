# Proposal: date-births-and-work-out-ages

## Why

An age is written as a sentence today, such as "Pip is 12 years old". The sentence is right on the day it is
saved and wrong a year later. A reader has no date to count from, so it repeats the old number or says nothing.

The closest existing option is a vault facet of kind `date`. Three parts are missing. A facet holds an exact date
only, so "about 2011" has no place. No reader works out an age from it. And each vault would choose its own field
name, so no reader could find it.

## What Changes

- Two page fields, `birth_date` and `death_date`, in the shipped `page-fields` pack, with a new closed role
  `life-date`. One value holds the date and how much of it is known: `2011-05-03`, `2011-05`, `2011`, or `2011~` for
  about 2011. A death date also takes `../2026-12-26`, on or before that day.
- Every entity type takes them, except a type that sets the closed attribute `life_span: false`. The core pack sets
  it on organisations, concepts, libraries and decisions. An animal type of a vault works with no edit.
- `read_page` and `fetch` add an `age`, worked out on the day of the read and never stored.
- The bootstrap and the skill say when to save the fields and which forms they take.

## Capabilities

### New Capabilities
- `entity-life-dates`: the two fields, their forms, their checks and the worked-out age.

### Modified Capabilities
- `entity-type-registry`: a type can declare that its pages have no life span.
- `page-field-registry`: the role `life-date`.

## Impact

- `src/evermatter/vocabulary/packs/core/`: `page-fields.yaml` and `entity-types.yaml`.
- `src/evermatter/`: `page_fields.py`, `entity_types.py`, `semantic_contract.py`, `link.py`, `kind_move.py`,
  `set_frontmatter_field.py`, `commands.py`, `read_engine_client.py`, and a new `life_dates.py`.
- The bootstrap, and the shipped skill's page types reference.
- No stored page changes. A page without the fields reads as before.

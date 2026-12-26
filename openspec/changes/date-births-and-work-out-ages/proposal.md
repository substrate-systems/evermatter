# Proposal: date-births-and-work-out-ages

## Why

An age is written as a sentence today, such as "Pip is 12 years old". The sentence is right on the day it is
saved and wrong a year later. A reader has no date to count from, so it repeats the old number or says nothing.

The closest existing option is a vault facet of kind `date`. It covers one part: a vault can declare a
`birth_date` facet on its own type. Three parts are missing. A facet holds an exact date only, so "about 2011"
has no place. No reader works out an age from it. And each vault would choose its own field name, so no reader
could find it.

## What Changes

- Two page fields, `birth_date` and `death_date`, each with a precision field beside it. The shipped
  `page-fields` pack declares them with a new closed role, `life-date`.
- An entity type says whether its pages have a life span, with a new closed attribute `life_span: true`. The core
  pack sets it on `person`. A vault sets it on its own types, such as an animal type.
- The `date-precisions` pack gains `about_year` for these two fields: the year is a best estimate.
- Readers that serve an entity page add an `age`, worked out on the day of the read and never stored. It says
  "about" when the date is an estimate, and gives two values when the date allows two.
- `edit_note` takes an age with the day it was true, and returns the birth date that follows from it as a
  proposal. Nothing is written until the caller sends that date.

## Capabilities

### New Capabilities
- `entity-life-dates`: the two fields, their precision, the worked-out age and the proposal from a stated age.

### Modified Capabilities
- `entity-type-registry`: a type declares whether its pages have a life span.

## Impact

- `src/evermatter/vocabulary/packs/core/`: `page-fields.yaml`, `date-precisions.yaml`, `entity-types.yaml`.
- `src/evermatter/`: `page_fields.py`, `date_precision.py`, `entity_types.py`, `set_frontmatter_field.py`,
  `link.py`, `commands.py`, and a new `life_dates.py`.
- The shipped skill's page types and vocabulary references.
- No stored page changes. A page without the fields reads as before.
- The Rust read engine leaves a page that has a life date to Python until it computes the same age.

# Design: date-births-and-work-out-ages

## Context

`date_precision.py` already reads a shipped pack that says how much of a unit's date is known. `page_fields.py`
gives a frontmatter field a closed role, and `self_identity` shows the pattern for a type that may carry such a
field: the pack declares a closed attribute, a vault type may set it, and code reads the attribute and never a
type key. This change uses all three.

## Goals / Non-Goals

**Goals:** a birth date that can be an estimate; an age that is right on the day of the read; no list of types,
field names or age words in code.

**Non-goals:** finding age sentences by their words, in any language; birthday reminders; age ranges for
organisations or things; rewriting a page without the caller's say.

## Decisions

### D1. The fields are shipped page fields, not vault facets
A facet name belongs to a vault, so no shipped reader can rely on it. The `page-fields` pack declares both
fields with the role `life-date` and a closed `bound`: `start` or `end`. Code finds them by role and bound. A vault
overlay may retire them and nothing else, as for every page field.

A vault may already declare a facet named `birth_date`. The shipped field wins, the facet becomes a finding that
says so, and the stored value is read as the shipped field. A value that is no ISO date is left as it is and gives
no age.

### D2. A type opts in with `life_span`
`life_span: true` is a closed attribute like `self_identity`. The core pack sets it on `person`. No core animal
type ships: a vault that already defines one would collide with it, and a colliding vault entry stops loading. A
write of a life date on a type without the attribute is refused, and the refusal names the type and the
attribute to set.

### D3. A date stays an ISO date, with its precision beside it
`birth_date: 2011-01-01` with `birth_date_precision: about_year` reads as "about 2011". A date without a precision
is exact to the day. A birth date takes `day`, `month`, `year` and `about_year`; a death date takes those and
`on_or_before`. For a month or a year, both fields hold the first day of the period. The pack names this for each
field, so the end rule of a unit's `until` does not apply here.

The alternative was one text value such as "~2011". It needs a parser, breaks date filters and reads differently
in each language.

### D4. The age is worked out at read time
The precision gives the earliest and the latest day of birth. The age is the number of full years on the day of the
read, counted from each. One value when they agree, two when they differ, and "about" for an estimate, counted from
the middle of the year. Under two years it is counted in months when the date is known to the month or the day.
With a death date, the age is the age at death. When the death date is only an upper bound, there is no age,
because none can be known.

A birth date after the day of the read gives no age and a finding. The age is never written to a page, an index or
a cache that outlives the day.

### D5. A stated age becomes a date only as a proposal
"12 years old", true on 3 May 2024, means a birth between 4 May 2011 and 3 May 2012. `edit_note` takes the age and
that day and returns the one year whose middle falls in that range, here 2011, as `about_year`, with the exact call
that saves it. D4 counts an estimate from the middle of its year, so a read on the stated day gives the stated age
back. The estimate can be a year out, and "about" says so. The agent finds the sentence; the server never searches prose for ages.

### D6. The Rust read engine refuses first
A page with a life date is a refusal in the engine, so Python answers. The engine gains the computation later, with
a parity test.

## Risks / Trade-offs

- An age for someone who has died, on a page that does not say so, is wrong. → The skill tells the agent to save a
  death date when it learns of a death, and `on_or_before` covers an unknown day.
- A birth date is personal. → The field follows the page's existing disclosure rules, and so does the age: a reader
  who may not see the date gets no age.

## Open Questions

None that block. Whether the engine should compute ages waits for a measured need.

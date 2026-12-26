# Design: date-births-and-work-out-ages

## Context

`page_fields.py` gives a frontmatter field a closed role from a shipped pack. The owner's self mark is the
precedent: the pack names the field, an entity type attribute says who may carry it, and
`semantic_contract._self_mark_findings` checks it for every writer. This change follows it, with one difference in
the default (D2).

## Goals / Non-Goals

**Goals:** a birth date that can be an estimate, saved in one call; an age that is right on the day of the read; no
list of types, field names or age words in code.

**Non-goals:** finding age sentences by their words; an operation that turns a stated age into a date; ages in
recall leads, which carry no entity fields today; ages in months; birthday reminders.

## Decisions

### D1. One value holds the date and its precision
The forms are those of ISO 8601-2: a day, a month, a year, `~` after any of them for an estimate, and `../` before a
day for an upper bound. A second precision field, as a unit's `as_of` has, does not work here: `set_fields` changes one
field per call, so the page would say "born on 1 January 2011" until the second call came. The reader also accepts
what YAML makes of a value typed without quotes: a number for `2011` and a date for `2011-05-03`.

### D2. A type opts out
`life_span: false` is a closed attribute. The core pack sets it on `organization`, `concept`, `library` and `decision`.
An opt-in would refuse every animal page until someone edited the vault's registry. The attribute is not inherited,
because an animal type may have `concept` as its parent. The cost is that a vault type such as a place takes a birth
date until the vault says otherwise. Nobody loses by that.

The check and the age apply to entity pages only. On any other page the key stays an ordinary key, because another
app may have written it. An entity type that is not registered takes life dates.

No core animal type ships: a vault type with the same name would collide with it and stop loading.

### D3. One check for every writer
The check sits in `semantic_contract.py` beside the self mark. It runs when a write changes a life date or the page's
type, so an old value blocks no unrelated edit. It refuses an unknown form, a birth or a
death whose earliest day is after the owner's local day, a death whose latest day is before the earliest birth, and a
type with no life span. Each refusal names the field and the forms or the attribute.
A kind move to a type with no life span is refused in the same words. `set_frontmatter_field` runs the form check before
it writes the line, because an impossible day such as `2011-02-30` fails there first, with a message that names no field.

### D4. An existing facet keeps working
A vault may declare a facet named `birth_date` or `death_date` today. It stays valid, and its value is read as the
shipped field. `facets` takes the two names on every type, declared or not, because `create-entity` has no other argument
for them, and it checks them by D1 and D3 instead of the facet's own kind. A type that declares such a facet takes life
dates whatever its `life_span`. A facet declared with several values keeps its own rules and gives no age, because one
birth cannot be read from a list. The audit names the facet as no longer needed, unless its type has `life_span: false`, where the
facet is what allows the dates. That is no registry finding, because any registry finding blocks a save of the whole registry.

### D5. The age is worked out on each read
The value gives an earliest and a latest day of birth, and the latest is never after the day counted to. The age is the
number of full years to that day, from each end. One value when they agree; "X or Y" when they are one apart; "from X
to Y" when they are further apart. An estimated date counts as the middle of its period, and a year as 1 July, and marks the age
"about"; the age is still two values when the other date is a range. Zero reads as "under 1".

The day is the owner's local day from `agenda.local_day`. With a death date, the count stops there, and the
latest death is never after the day of the read. With a death known
only by an upper bound there is no age. A stored value that breaks a rule of D3 gives no age, and the
read says why. A page whose frontmatter cannot be parsed reads as it does today.

The age is computed after the release check in the page read. It never enters `entity_registry`'s cached records or a
released page's version hash, because both outlive the day.

### D6. The Rust read engine leaves these pages to Python
Both key lists in `read_engine_client.py` gain the two fields, so a full read and a frontmatter-only read go to Python.
The pack names the fields, so the lists take them from there. Porting the count waits for a measured need.

## Risks / Trade-offs

- An age for someone who has died, on a page that does not say so, is wrong. → The guidance tells the agent to save a
  death date when it learns of a death, and `../` covers an unknown day.
- An estimate can be a year out. → The answer says "about".
- A birth date is personal. → The age follows the field: a reader who may not see the date gets no age.

## Open Questions

None that block.

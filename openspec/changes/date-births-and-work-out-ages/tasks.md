# Tasks: date-births-and-work-out-ages

## 1. Registries

- [x] 1.1 `page-fields`: the role `life-date` with `bound: start|end` and the two fields. Test: a malformed entry fails the pack load, and an overlay cannot grant the role.
- [x] 1.2 `entity-types`: the closed attribute `life_span`, `false` on four core types, not inherited, kept by a proposal round trip. Test: a vault type under `concept` takes life dates.

## 2. Dates and ages

- [x] 2.1 `life_dates.py`: parse and show each form, and count the age. Test: birthdays, 29 February, each grain, estimates, born this year, deaths of each form, two ranges, an estimate with a range, and a read on the stated day that gives a stated age back.

## 3. Writes

- [x] 3.1 The check in `semantic_contract.py`, run when a life date or the type changes. Test: `edit_note`, `link`, `create_file`, a whole-page edit and a kind move, each with `2011~` accepted, `2011-02-30` refused and the message text; and an ordinary note with such a key stays editable.
- [x] 3.2 `facets` takes the life dates on every type with a life span, and a declared facet of the same name stays valid. Test: a new person with `2011~`; and a vault that declares the facet, also on `concept`, loads, writes through `facets`, saves its registry and reads the age.

## 4. Reads

- [x] 4.1 `read_page`, its frontmatter-only form and `fetch` carry the dates and the age. Test: each reader on two different days with no write between them, and in a time zone where the local day differs from UTC.
- [x] 4.2 A caller who may not see the date gets neither. Test: a restricted caller on each reader of 4.1.
- [x] 4.3 `read_engine_client.py` leaves these pages to Python in both key lists. Test: the parity suite with such a page.

## 5. Guidance and proof

- [x] 5.1 The bootstrap line, and the page types reference in the skill. Test: the scaffold leak test and the bootstrap budget.
- [ ] 5.2 Compare a real model with and without the change on a few invented turns that state an age, a birthday and a death, at one draw each. Expected cost: under 1 dollar. Report it as a single draw, not as proof.
- [ ] 5.3 Add the user note, sync the specs and archive the change.

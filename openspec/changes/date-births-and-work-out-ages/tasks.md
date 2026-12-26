# Tasks: date-births-and-work-out-ages

## 1. Registries

- [ ] 1.1 `page-fields`: the closed role `life-date` with `bound: start|end`, the two fields and their precision fields. Test: a malformed entry fails the pack load.
- [ ] 1.2 `date-precisions`: `about_year`, and which life date takes which precision. Test: a unit's `as_of` and `until` accept exactly the precisions they accepted before.
- [ ] 1.3 `entity-types`: the closed attribute `life_span`, set on `person`, inherited, kept by a proposal round trip. Test: a vault type sets it, and a child type inherits it.
- [ ] 1.4 A vault facet that names a life-date field becomes one finding, and the other facets of its type still load. Test: that vault loads and its stored value reads as the shipped field.

## 2. Writes

- [ ] 2.1 `edit_note` and `link` accept the fields on a type with a life span and refuse them elsewhere, before any change. Test: both writers, both outcomes, with the message text.
- [ ] 2.2 Refuse an unknown precision and a date that is not the first day of its period, with the value to send. Test: each refusal, then the named value succeeds.
- [ ] 2.3 The proposal from a stated age. Test: it returns the date and the call, writes nothing, that call then succeeds, and for each day of two years and ages 0 to 100 the date gives the stated age back.

## 3. Reads

- [ ] 3.1 `life_dates.py`: the age from a birth date, a death date, their precisions and a day. Test: birthdays, 29 February, month and year grain, estimates, months, death, upper bound and a future date.
- [ ] 3.2 `read_page` and entity leads in recall carry the dates, their precision and the age. Test: each reader, on two different days, with no write between them.
- [ ] 3.3 A caller who may not see the date gets no age. Test: a restricted caller on each reader of 3.2.
- [ ] 3.4 The Rust engine leaves a page with a life date to Python. Test: the parity suite with such a page.

## 4. Guidance and proof

- [ ] 4.1 The skill's page types and vocabulary references say when to save a life date and that an age is never saved as a sentence alone. Test: the scaffold leak and budget tests.
- [ ] 4.2 An agent that is told an age, a birthday or a death saves the field; compare with and without the change on a real model.
- [ ] 4.3 Add the user note, sync the specs and archive the change.

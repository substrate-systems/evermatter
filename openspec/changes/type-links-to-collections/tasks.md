# Tasks

## 1. Role and target

- [x] 1.1 Add the pack-only `collection` role to `note_types.py`, declare it on the shipped `collection` type, and refuse it on a vault type. Check: a manifest page fits `role:collection`; the other role predicates select the same pages as before; a vault type with role `collection` is refused.
- [x] 1.2 Classify a manifest's status in its page state, and let `qualify_relation` admit a live manifest as the target of a relation whose effective object endpoints name `role:collection`. Check: `recorded_in` to a manifest qualifies in a file-mode vault; `supports` to a manifest stays `ineligible_target`; a prose link to a manifest does not satisfy connectivity and a `recorded_in` edge does; a vault extension of `recorded_in` also qualifies; a withheld manifest gives the same edge, menu and resolver result as an absent page.
- [x] 1.3 On a store-mode vault with a Records and a Planning collection whose views are published, check that `recorded_in` to each manifest path resolves with page type `collection` and qualifies, and that a restricted writer without access to the view gets an unresolved target and the same menu as a vault without the collection.

## 2. Relation

- [x] 2.1 Add `recorded_in` to the core relation pack with its endpoints and the `recording` family, and update the relation compatibility golden. Check: an edge from a note to a manifest commits with no endpoint finding; a generic edge from a note or an entity to a manifest is refused with `recorded_in` first; a generic edge between two notes does not list it; an edge to a person gets the endpoint finding.

## 3. Teaching

- [x] 3.1 After task 1.3 passes, teach `recorded_in` with the manifest path in `references/planning-records.md`, including the last step of the table migration, which adds the edge after the import reports the collection ready, and regenerate every generated copy through its generator. Check: the scaffold leak test and the generated-copy checks pass.

## 4. Proof and delivery

- [x] 4.1 After task 3.1, prove on a real model that an agent that links a page to the collection holding its entries writes `recorded_in` with the manifest path, and that an agent given the refusal menu for a generic edge to a collection retries with `recorded_in`.
- [ ] 4.2 Say in the release note that the relation census counts edges to collections as note-to-note from this release.
- [ ] 4.3 Run the strict OpenSpec gate before and after the work, review, merge, release, and archive this change.

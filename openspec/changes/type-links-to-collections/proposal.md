# Proposal

## Why

A Records or Planning collection holds the entries of one subject, such as the expenses of a project or the service history of a car.
A page about that subject cannot say so.
A `## Relations` edge to a collection's manifest page never qualifies as a typed relation: the manifest's note type has no role, so the graph treats it as an ineligible target.
A prose link to the collection is kept only as a mention.

The existing path runs the other way. A collection whose rows name the page through a link field can declare a `subject` block, and recall then shows those rows' sums when a turn names the page.
That path needs a link on every row. It does not cover a page whose entries live in a collection whose rows do not name it, such as a car page and a service log that has one row per visit.

## What Changes

- Add the note-type role `collection`. Only the shipped pack may declare it, on the `collection` type, which is a collection's manifest page.
- Let a manifest page be the target of a relation whose effective endpoints name collections, and of no other relation. Such an edge connects its page to the vault like any typed relation; a prose link to a collection still does not.
- Add the core relation `recorded_in` ("Has its records in"): directed, written as a `## Relations` bullet, from a compiled or entity page to a page with the `collection` role.
- Teach it in the shipped skill with the manifest path that `query_records` returns, which resolves even when collection titles repeat, once a store-mode check shows the edge resolves.

Prose links and plain links to a collection stay as they are. The change `name-every-relation` decides the plain link for every pair.
Existing pages are not rewritten.

## Impact

Capabilities:

- `note-type-registry`: the `collection` role. The active change `add-note-type-registry` lists the closed role set in its delta; this change adds `collection` to that list as a pack-only role.
- `epistemic-relation-registry`: the core relation `recorded_in`.
- `semantic-write-contract`: a manifest page is a target for a relation that names collections.

Store mode needs no new mechanism: the collection store publishes each manifest as a view file at its path, which the corpus reads like any page. A store-mode check runs before the skill teaches the edge.

Code: the role set in `note_types.py`, the `collection` entry in the note-type pack, the typed-lane target check in `semantic_contract.py`, the `recorded_in` entry in the relation pack, the compatibility golden, and the scaffold reference `planning-records.md` with its generated copies.

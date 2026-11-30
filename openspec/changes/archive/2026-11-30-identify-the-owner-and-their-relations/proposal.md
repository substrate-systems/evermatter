## Why

Evermatter does not know which person page belongs to the owner of the vault.
Nothing marks that page, so a sentence such as "my friend" or "my wife" cannot
reach the graph. Today each person page holds its relation to the owner as free
text in a `relationship:` field, for example `relationship: friend`. The graph
holds no edge for it. The referent resolver reads the field only as loose words
that match a cue noun. A value also mixes a relation with a role and its
history, such as "former colleague; current collaborator".

The change `type-relations-between-entities` adds typed person relations
(`spouse_of`, `friend_of`, `colleague_of`, `knows` and others) and refuses a
plain link between two entities. It defers the owner's own relations, because
they need three things first:

- an identity for the owner's own person page;
- a reader that finds "my friends" through typed relations;
- a way to keep kin detail and former relationships.

This change gives the owner a person page that Evermatter knows, and records how
the owner relates to other people as typed relations.

## What Changes

The owner decided both open questions on 2026-11-30.

- **Where the identity lives (decision 1): a mark on the owner's page.** The
  owner's own page carries `self: true`. A person or an organization page can
  carry it, so a company that runs a vault marks its organization.
- **The `relationship:` field (decision 2): add typed links, keep the words.**
  The field keeps the owner's own words. Where they name a relation, a typed
  relation to the owner's page is added beside them, with its full record:
  start, end (with its precision, or an upper bound), source and strength.

Under both decisions, these parts hold (design "Settled decisions"):

- Bootstrap and recall report the owner's page to the owner by title and
  reference, or a visible state: `unidentified`, `ambiguous` or `unknown`.
- A person's relation to the owner is a typed relation on that person's page,
  pointing at the owner's page. A directed relation names the person's end.
- A relation with more to say uses a rich unit: strict ISO dates with a stated
  precision (day, month, year, or "on or before" for an end), a source row,
  the owner's words in the body, and a separate belief unit when the owner is
  unsure. An ended edge is history, not a current relation.
- The core pack adds `parent_of`, `child_of` and `sibling_of`. `kin_of` stays
  for other relatives.
- Resolving "my mother" in recall stays with `resolve-kinship-in-recall`, which
  reads the field. The field stays, so it needs no change.
- The agent captures the owner's own relations from passing speech, without
  being asked, under the live capture policy.
- Every relational phrase becomes a typed relation, through a new relation type
  when none fits.
- No existing page changes in a migration without the owner's confirmation of
  its exact lines.

## Capabilities

### New Capabilities

- `owner-identity`: the self mark on the owner's own page, which entity types
  may carry it, how Evermatter reports it, and what happens when it is missing
  or ambiguous.

### Modified Capabilities

- `epistemic-relation-registry`: the new kin relations.
- `markdown-relations`: an edge from a rich unit takes the unit's dates;
  unit dates state their precision.
- `entity-type-registry`: the `self_identity` attribute, and the person type's
  `relationship` field as the owner's own words.

## Impact

- Code: the graph builder and its sidecar schema (edge dates), the context
  catalogue and `page-fields` roles, bootstrap and recall, the
  create-entity writer, and the untyped-relation refusal text in
  `relation_barrier.py`.
- Vocabulary: `relations.yaml`, `entity-types.yaml` and a new `date-precisions.yaml` in the core pack, and
  `page-fields.yaml`.
- Graph: no schema change; edge dates are read from the authoring unit. The
  context catalogue rebuilds once on upgrade for the self mark. The `find`
  relation filter marks an ended edge as history.
- Skill scaffold: the People section of `page-types.md` and the relation
  teaching in the shipped skill.
- Existing vaults: an owner-confirmed migration that adds typed relations
  beside `relationship:` values. Nothing is rewritten without that
  confirmation.
- Depends on `type-relations-between-entities` for the person relations and the
  plain-link refusal.

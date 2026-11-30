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

The owner chooses between options on two decisions; `design.md` compares them
and gives a recommendation for each.

- **Where the identity lives (decision 1).** Option A marks the owner's person
  page with a closed page field, `self: true`. Option B names the owner's page
  in a vault identity file under `_Schema/`, which can later name a page for
  each audience.
- **What happens to the `relationship:` field (decision 2).** A value holds a
  relation, a role and context in the owner's words. Option 1 keeps the words
  and adds a typed relation to the owner's page where they name one. Option 2
  keeps the field as it is, with no links. Option 3 moves everything out and
  retires the field.

Whatever the owner picks, these parts hold (design "Settled decisions"):

- Bootstrap and recall report the owner's page to the owner by title and
  reference, or a visible state: `unidentified`, `ambiguous` or `unknown`.
- A person's relation to the owner is a typed relation on that person's page,
  pointing at the owner's page. A directed relation names the person's end.
- A former relationship or kin detail uses a rich unit that carries the
  relation with `as_of`, `until` and a body. An edge past its `until` date is
  history, not a current relation.
- The core pack adds `parent_of`, `child_of` and `sibling_of`. `kin_of` stays
  for other relatives.
- Resolving "my mother" in recall stays with `resolve-kinship-in-recall`, which
  reads the field. Its registry entries gain the typed relation key they stand
  for, the one source of which words name which relation.
- No page changes without the owner's confirmation of its exact lines.

## Capabilities

### New Capabilities

- `owner-identity`: how a vault names the owner's person page, how Evermatter
  reports it, and what happens when it is missing or ambiguous.

### Modified Capabilities

- `epistemic-relation-registry`: the new kin relations.
- `markdown-relations`: an edge from a rich unit takes the unit's validity
  dates.
- `entity-type-registry`: the meaning of the person type's `relationship` field
  (decision 2).

This change carries the deltas that hold under every option. The deltas for
decisions 1 and 2 follow the owner's choice.

## Impact

- Code: the graph builder and its sidecar schema (edge dates), the context
  catalogue and `page-fields` roles under option A, bootstrap and recall, the
  create-entity writer, and the untyped-relation refusal text in
  `relation_barrier.py`.
- Vocabulary: `relations.yaml` and `entity-types.yaml` in the core pack, and
  `page-fields.yaml` under option A.
- Graph: one rebuild per vault on upgrade, for the edge dates. The `find`
  relation filter leaves out edges past their `until` date by default.
- Skill scaffold: the People section of `page-types.md` and the relation
  teaching in the shipped skill.
- Existing vaults: an owner-confirmed migration of `relationship:` values under
  option 1 or 3. Nothing is rewritten without that confirmation.
- Depends on `type-relations-between-entities` for the person relations and the
  plain-link refusal. Meets `resolve-kinship-in-recall` at its registry
  (design decision 7).

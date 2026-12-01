# Design

## Context

- A structured collection (Records or Planning) has a manifest page (`_collection.md` in the collection's folder, such as `Knowledge Base/Records/<Name>/_collection.md`) of note type `collection`, with an `exomem_id` and `lifecycle: active`.
- The note-type registry gives a type at most one role from a closed set: `compiled`, `entity`, `source` and `evidence`. Code selects pages only by role, never by type key (repository rules C4 and C6). The `collection` type has no role.
- A typed relation edge qualifies only when its target is an eligible governed page: `qualify_relation` checks `eligible_governed_paths` (compiled and entity pages). An edge to a manifest page is marked `ineligible_target`. The connectivity rule uses a wider set (`note_types.connectable`, which adds source pages); this change leaves it alone.
- In store mode the collection store publishes each collection's manifest as a view file at its manifest path (`collection_store/writer.py`, `views.py`), for Records and Planning. The page store leaves Records and Planning unowned, so the corpus reads those files from disk like any page, and its resolver maps include them. Visibility comes from the collection's own governance (`collection_store/governance.projection_decision`): a caller who may not see the view gets it as an absent page.
- A relation may declare `endpoints`, written as `entity:<type>`, `entity:*` or `role:<role>`. An edge outside its relation's endpoints gets a non-blocking finding.
- A collection can declare a `subject` block over a row link field; recall then serves `subject_records` for a page that the turn names.
- Collection titles can repeat. The skill already tells agents to use the `manifest_path` that `query_records` returns.

Primary source: the roster row "The model keeps misusing a tool/MCP surface" points to *Writing effective tools for agents*: give agents meaningful names, and let tool responses steer them to the right call.

## Decisions

### 1. A pack-only `collection` role

The change adds `collection` to the closed role set and declares it on the shipped `collection` type.
Only the shipped pack may declare it: a vault type that declares it is refused, as for the `profile` attribute.
The role means "a collection's manifest page", and only the product writes one.

Effects:

- The role predicates for `compiled`, `entity`, `source` and `evidence` stay false for a manifest page, and the ranking factor stays neutral.
- `connectable` does not change, so a prose link to a collection still does not count as a page's connection to the vault. A qualified typed edge to a manifest does (decision 2).
- The relation census classifies an edge that touches a manifest page as `note_to_note` instead of unknown. Its generic-share trend changes at this release, and the release note says so.

`collection-summary` and `collection-saved-view` keep no role. They are generated views, not the collection.

The `note-type-registry` capability has no canonical spec yet: the active change `add-note-type-registry` holds its requirements and has no owner. Archiving this change creates the capability with the role requirement alone. When `add-note-type-registry` archives, its own requirements join it; this change already amends that change's closed role list.

A note-type key in an endpoint, such as `note:collection`, would let the registry name a collection without a role. But the typed-lane target check is code, and code may branch only on a role, so the role serves both.

### 2. A manifest page is a target only for a relation that names collections

`qualify_relation` admits a live manifest page as the target of a relation whose effective object endpoints, its own or inherited from its parent, name `role:collection`, and of no other relation.
The test reads the relation's declared endpoints, which are registry data, and the target's role. It compares no relation key.
So `recorded_in` to a manifest qualifies, while `supports` to a manifest stays `ineligible_target` as today.
A manifest is never a governed authoring page, so nobody authors relations on it.
A qualified `recorded_in` edge connects its page to the vault like any typed relation, so a page whose only edge says where its records are satisfies the connectivity rule. A prose link to a manifest still does not.
The page state classifies a manifest's lifecycle like a connectable page's, so "live" has a basis. A manifest carries `lifecycle: active` and no `status`, and a missing status counts as live, so a retired collection stays a valid target; that is intended, since its records still exist.

In file mode the manifest sits under the governed folder, is read-write and is live (`lifecycle: active`), so it qualifies once this rule exists.
In store mode the manifest's view file is a page on disk, so the same rule applies without new machinery. Task 1.3 proves it on a store-mode vault before the skill teaches the edge and before the real-model proof, because a vault in store mode is the common case.
Between a collection's create or revision and the publication of its view, a link to it is briefly unresolved or meets the older view; it resolves on the next corpus update. The table-migration teaching tells the agent to add the edge after the import reports the collection ready.
If views are switched off for a vault, its manifests cannot be targets; the edge stays unresolved there.
The role, relation and target rule change one thing a user can see: the refusal menu for a generic edge to a manifest lists `recorded_in`, and the release note says so.
A manifest that the writer cannot see resolves like an absent page, through the same visibility as other pages: the edge, the menu and resolver ambiguity all match a vault without it.

### 3. The relation `recorded_in`

```yaml
recorded_in: {description: Has its records in, family: recording, direction: directed, origins: [semantic_relation], endpoints: {subject: [role:compiled, role:entity], object: [role:collection]}}
```

- It is directed and has no inverse. The reverse view is the collection's backlinks.
- It carries no behaviour and joins no dimension. It is not a citation and lends no support: it says where entries are kept, not that they prove the page.
- `cites` and `evidenced_by` accept the `collection_link` origin, but that origin is a record's link field pointing at a page, the other direction. Reusing either would claim that the collection supports the page.
- It carries no bootstrap `teach` line. Bootstrap teaches two relations to every session, and this one is needed only when a page links a collection.

### 4. Menu

No ranking code changes.
`recorded_in` is the only relation whose endpoints admit a collection, so it heads the menu for an edge to a manifest page. For an entity subject it ranks through the wildcard tier, because `role:entity` counts as a wildcard; nothing else competes.
For any other target its object endpoint does not fit, so it stays off the menu.

### 5. Relation to the `subject` block

The two paths cover different pages.
The `subject` block runs from the rows to a page and needs a link field on every row.
`recorded_in` runs from the page to the collection and needs no row link.
Recall does not read `recorded_in` in this change. A recall lane that follows links to collections can read the qualified edge later.

### 6. Teaching

`references/planning-records.md` gains one paragraph: a page whose subject has its entries in a collection writes `- recorded_in [[<manifest_path>]]` under `## Relations`, with the path that `query_records` returns.
The steps for migrating a Markdown table into Records end with that edge on the page that held the table.
The generated copies of the scaffold are regenerated through their generators.

## Out of scope

- Refusing the plain link to a collection. The change `name-every-relation` decides the plain link for every pair.
- An inverse relation, or relations authored on manifest pages.
- Links from a record to a page, which the `collection_link` origin already covers.
- Resolving a collection by its title. Titles repeat; the manifest path is the stable target.
- Rewriting existing pages that link a collection.

## Context

Four facts in the current code shape this design.

- **No page is the owner's.** No page field, setting or registry entry names the
  owner's person page. `change_settings` holds only engagement levels. The
  `owner` audience in `governance/principal.py` is an access identity, not a
  page.
- **The global profile is not an identity.** A profile page with no `topics`,
  or a page marked `stance: true`, supplies the owner's standing preferences
  (`stance.py`). It is a note, not an entity, so no typed person relation can
  end on it.
- **The `relationship:` field is read, but only as words.** `entity_registry.py`
  loads the field into `EntityRecord.relationship`. `referent_resolution.py`
  splits it into tokens and counts a token that matches a cue noun as attribute
  evidence. So "my friends" can match a page with `relationship: friend`, but
  the graph holds no edge, and "former colleague, now friend" reads as three
  loose words.
- **Typed person relations exist.** The change
  `type-relations-between-entities` adds `spouse_of`, `partner_of`,
  `friend_of`, `colleague_of`, `manages`/`reports_to`, `knows` (ranked last
  through the `fallback` behaviour) and `kin_of`. It refuses a plain link
  between two entity pages. Until this change lands, it tells writers to keep a
  person's relation to the owner in the `relationship:` field.

A rich semantic unit can already carry `relations:`, `as_of` and `until` rows on
an entity page (`semantic-authoring.md`). A relation edge does not yet carry the
unit's dates.

The roster row that fits is "Context is wrong, bloated, stale, or missing", which
starts with Anthropic's "Effective context engineering for AI agents" (roster
section 2). Its point for this design: give the agent the smallest context that
answers the turn. Here that is one identified page and its typed edges, read
just in time, instead of free-text labels on every person page.

## Goals

- Evermatter knows the owner's person page and says so to agents.
- "My wife", "my friend" and "my colleague" resolve through typed edges.
- A former relationship and kin detail stay recorded without a free-text field.
- An existing vault moves over only by lines that the owner confirms.

## Non-goals

- A person page for each guest audience of a shared vault. Option B leaves room
  for it; neither option builds it.
- Resolving a relation between two other people ("Robin's wife"). Typed
  relations already carry it, and the referent resolver keeps its current rules
  for it.
- Parsing possessives such as "my". The design needs no word list for them
  (decision 7).
- A data migration without the owner's confirmation.

## Decision 1, for the owner: where the identity lives

### Option A: a page field on the owner's person page (recommended)

The owner's person page carries `self: true`. The core `page-fields` pack
declares the field with a closed role. Code reads the role, not a key.

- The create-entity writer and `edit_note` accept the field only on a person
  page. A write that would give a second live page the field is refused, and
  the refusal names the page that holds it.
- When two live pages carry it after an outside edit or a sync conflict,
  Evermatter reports the identity as `ambiguous` and raises an upkeep finding
  that names both pages. It never picks one.
- The mark travels with the page: a move, a rename or a plain Markdown editor
  keeps it.

Cost: one page field, one uniqueness check at write, and one finding. It names
the owner only. A guest audience has no page.

### Option B: a vault identity file

`_Schema/identity.yaml` names the owner's page by its stable reference, in an
`audiences` map whose first key is `owner`. A governed `manage_memory`
operation writes it.

- A reference to a missing or retired page makes the identity `unidentified`,
  and an upkeep finding names the dead reference.
- The map can later name a page for each guest audience, so "my" resolves per
  caller in a shared vault.
- The file is not visible from the page. A person who reads the vault in a
  plain Markdown editor does not see which page is the owner's.

Cost: a new overlay file, a write operation, a dangling-reference check and a
doctor line.

### Why A is recommended

Each vault has one owner today: a cloud cell serves one owner, and a guest
audience reads but does not author the owner's relations. A covers that with the
least new machinery, and it stays visible where the owner looks. If shared
vaults later need a page per audience, B's file can start with `owner` read
from the marked page, so A does not block B.

Two other places were rejected. Inferring the owner from the global profile or
from the name on a page guesses where a fact belongs. A host setting, like the
remote owner binding, ties vault data to one machine's environment.

## Decision 2, for the owner: the `relationship:` field

### Option 1: move each value into a typed relation, then retire the field (recommended)

- A migration proposal lists, for each person page with the field, the typed
  relation or rich unit that would replace it. The owner confirms the exact
  lines. Unconfirmed pages keep the field.
- After the owner confirms, the writer refuses new `relationship:` values, and
  the refusal names the relation to write instead. Existing values stay
  readable until migrated.
- The referent resolver stops reading the field once the vault has no live
  values left. Until then it reads both.

Cost: one migration and a short period with two readers. Result: one place for
each fact.

### Option 2: keep the field as a display label beside the relation

The writer records both. The resolver reads the edge. The label carries
nuance such as "former colleague, now friend".

Cost: two records of one fact. They drift, and a reader cannot tell which one
is current. The rich unit in decision 5 already carries the nuance.

### Option 3: make the field typed, and derive the edge from it

The field takes relation keys only, such as `relationship: friend_of`. The
compiler derives an edge from this page to the owner's page.

Cost: a new kind of edge whose target is implied rather than written. A key in a
field cannot carry `as_of`, `until` or kin detail, so former relationships still
need a second form.

## Settled decisions

These hold under every option. Each is open to challenge.

### 3. Agents see the owner's page

Bootstrap and `recall_context` report `owner_page`: its title and reference, or
the state `unidentified` or `ambiguous`. With `unidentified`, the report names
the route to set it. An unknown identity is never shown as an empty value.

The skill scaffold teaches: when the owner names themselves and no page is the
owner's, propose marking their person page, and write it only after they
confirm.

### 4. Where the relation is written

A person's relation to the owner is a typed relation between that person's page
and the owner's page. The writer puts it on the other person's page, for
example `- friend_of [[Owner name]]`. Three reasons:

- The writer is on that page when it learns about the person.
- The owner's page would otherwise take a write for every new person, and one
  hot page serialises writes.
- A symmetric relation reads the same from both ends; a directed one names the
  correct side (`reports_to` on the report's page).

### 5. Former relationships and kin detail

A rich unit carries the relation with dates and a body:

```markdown
## Relationship
- relations: spouse_of: [[Owner name]]
- as_of: 2015-06-01
- until: 2021-03-31

Married in 2015; divorced in 2021.
```

An edge from a rich unit takes the unit's `as_of` and `until`. Recall and the
referent resolver treat an edge past its `until` date as history: it does not
answer "my wife" today, and it still shows on a read of the page.

### 6. Kin relations

The core pack adds `parent_of` and `child_of` (inverses) and `sibling_of`
(symmetric), in the `kinship` family. Parent, child and sibling are the kin
relations that an owner names most often. `kin_of` stays for other relatives,
with the detail ("maternal aunt") in the unit body.

### 7. Cue nouns live in the relation registry

Each person relation may declare `cue_nouns`, as entity types already do. For
example, `spouse_of` declares `wife`, `husband` and `spouse`. A vault overlay
adds words and other languages. The referent resolver adds these nouns to cue
detection. Code holds no list of relationship words.

### 8. How the resolver uses the owner's edges

When the owner's page is identified, an edge between it and a candidate counts
as graph evidence for the candidate if the cue noun belongs to the edge's
relation. Current edges only (decision 5). The resolver does not look for
"my": a cue noun alone triggers the check, and the existing rule of exact name
or two independent evidence kinds still decides. The read is one indexed lookup
of the owner page's edges for the cue's relations, per turn.

When the identity is `unidentified` or `ambiguous`, the resolver keeps its
current behaviour and reports the state.

### 9. `[relationship]` observations

`[relationship]` is a vault category, not a core one. An observation that quotes
what was said about a relationship stays as evidence. The migration proposal in
option 1 or 3 may suggest a relation from it; the owner confirms each line.

### 10. Teaching and refusals

The People section of the scaffold and the untyped-relation refusal in
`relation_barrier.py` change from "record it in the `relationship` field" to
"write a typed relation to the owner's page". The exact text follows decision 2.

## Scale

The product targets many users, each with their own vault, which can hold tens of thousands
of pages. The owner reference loads with the entity registry, which is cached
per vault and checkpoint and never built on a request thread. Decision 8 adds
one indexed edge read per cue, bounded by the cue's relations. It adds no read
per person page. The referent stage keeps its current latency budget, and the
implementation proves it with a before and after on the referent benchmark.

## Risks

- **A wrong mark.** If the wrong page is marked, every "my" edge points at it.
  Mitigation: the mark is written only on the owner's confirmation, and
  bootstrap shows it on every session.
- **Relation cue nouns over-match.** "Robin's wife" also checks the owner's
  `spouse_of` edge. It is one evidence kind of two, so it cannot resolve a
  candidate alone. The real-model check covers this case.
- **Migration scale.** A vault with many person pages produces a long proposal.
  The proposal groups pages by proposed relation, so the owner confirms a group
  at once.

## Proof plan

The highest-level check is a real-model run on a fixture vault with an owner
page and a dozen people. It asks "who is my wife?", "save that Sam is my
colleague", and "what does Robin's wife do?". It passes when the answers follow
the typed edges, the save writes `colleague_of` on Sam's page, and the third
question does not pick the owner's spouse. Unit tests cover the uniqueness
refusal, the `ambiguous` state and an edge past `until`.

## After the choice

The deltas for decisions 1 and 2, and `tasks.md`, follow the owner's choice. Tell the owner of
`type-relations-between-entities` when the choice lands, because its scaffold
text and refusal remediation change with it.

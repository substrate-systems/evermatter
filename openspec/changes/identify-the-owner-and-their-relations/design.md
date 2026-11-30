## Context

These facts in the current code shape this design.

- **No page is the owner's.** No page field, setting or registry entry names the
  owner's person page. `change_settings` holds only engagement levels. The
  `owner` audience in `governance/principal.py` is an access identity, not a
  page.
- **The global profile is not an identity.** A profile page with no `topics`,
  or a page marked `stance: true`, supplies the owner's standing preferences
  (`stance.py`). It is a note, not an entity, so no typed person relation can
  end on it. The context catalogue indexes `stance: true` so that any thread can
  read it (`context_catalogue.py`).
- **The `relationship:` field mixes three things.** The scaffold's examples are
  `colleague`, `public-figure` and `source-author` (`page-types.md`). The first
  is a relation to the owner; the other two are roles. In practice a value also
  carries history and context, such as "former colleague; current
  collaborator". `entity_registry.py` loads the field, and
  `referent_resolution.py` counts its words as attribute evidence. The graph
  holds no edge for it.
- **Typed person relations exist.** `kin_of` is in the core pack. The change
  `type-relations-between-entities` adds `spouse_of`, `partner_of`,
  `friend_of`, `colleague_of`, `manages`/`reports_to` and `knows`, and refuses a
  plain link between two entity pages. Until this change lands, it tells
  writers to keep a person's relation to the owner in the `relationship:`
  field.
- **An exact relation lookup exists.** `find` takes `relations`, `relation_of`
  and `relation_direction`, so an agent that knows the owner's page can ask for
  that page's `spouse_of` edges directly.
- **"My mother" resolution has an owner.** The change `resolve-kinship-in-recall`
  (approved, in progress) resolves owner-relative words such as "my mother"
  for the owner audience. It reads `relationship:` values through a
  relationship-roles registry with labels per language.

The roster row that fits is "Context is wrong, bloated, stale, or missing", which
starts with Anthropic's "Effective context engineering for AI agents" (roster
section 2). Its point for this design: give the agent the smallest context that
answers the turn. Here that is one identified page and its typed edges, read
just in time, instead of free-text labels spread over every person page.

## Goals

- Evermatter knows the owner's person page and tells agents which one it is.
- How the owner relates to a person is a typed edge that the graph can follow.
- A former relationship and kin detail stay recorded.
- An existing vault moves over only by lines that the owner confirms.

## Non-goals

- Resolving "my mother" or "my wife" in recall. `resolve-kinship-in-recall`
  owns that; decision 7 says how the two changes meet.
- A person page for each guest audience of a shared vault. Option B leaves room
  for it; neither option builds it.
- A data migration without the owner's confirmation.

## Decision 1: where the identity lives (decided: option A)

### Option A: a page field on the owner's own page (chosen)

The owner's own page carries `self: true`. The core `page-fields` pack
declares the field with a new closed role, `identity`. Code reads the role, not
the key.

- The owner need not be a person. A company that runs a vault marks its
  organization page. An entity type allows the mark when its registry entry
  sets the closed attribute `self_identity: true`; the core pack sets it on
  `person` and `organization`. Code reads the attribute, never a type key.
- The create-entity writer and `edit_note` accept the field only on a page of
  such a type. A write that would give a second live page the field is refused, and
  the refusal names the page that holds it.
- When two live pages carry it after an outside edit or a sync conflict,
  Evermatter reports the identity as `ambiguous` and raises an upkeep finding
  that names both pages. It never picks one.
- The context catalogue indexes the field as it indexes `stance: true`, so a
  request thread reads the owner's page without a scan.
- The mark travels with the page: a move, a rename, a plain Markdown editor
  and the single-store backend all keep it, because it is a field of the page,
  not a file.

Cost: one page field, a new closed role in `page-fields`, a catalogue column,
one uniqueness check at write and one finding. It names the owner only. A guest
audience has no page.

### Option B, not chosen: a vault identity file

`_Schema/identity.yaml` names the owner's page by its stable reference, in an
`audiences` map whose first key is `owner`. A governed `manage_memory`
operation writes it.

- A reference to a missing or retired page makes the identity `unidentified`,
  and an upkeep finding names the dead reference.
- The map can later name a page for each guest audience, so "my" can resolve
  per caller in a shared vault.
- The file is not visible from the page. A person who reads the vault in a
  plain Markdown editor does not see which page is the owner's.

Cost: a new overlay file, a write operation, a dangling-reference check and a
doctor line.

### Why A

Each vault has one owner today: a cloud cell serves one owner, and a guest
audience reads but does not author the owner's relations. A covers that with the
least new machinery, and it stays visible where the owner looks. If shared
vaults later need a page per audience, B's file can start with `owner` read
from the marked page, so A does not block B.

Two other places were rejected. Inferring the owner from the global profile or
from a name guesses where a fact belongs. A host setting, like the remote owner
binding, ties vault data to one machine's environment.

## Decision 2: the `relationship:` field (decided: option 1)

A value holds up to three things: a relation to the owner ("friend", "mother"),
a role ("recruiter", "source-author"), and history or context ("former",
"current", "via a friend"). The options differ in where each part goes.

### Option 1: add typed links, keep the owner's words (chosen)

- The field stays, in the owner's own words. It keeps the detail that a
  relation key cannot hold: "mother" and "father" are both `parent_of`, and
  "former colleague" with no date is not a current relation. The approved
  `resolve-kinship-in-recall` keeps reading it, so "my mother" goes on
  resolving.
- Where the value names a relation, Evermatter also writes a typed relation
  between the person's page and the owner's page (decision 4). A former
  relation is recorded in full, with or without a known date (decision 5).
- The agent reads each value and drafts the relation lines it names, in a
  migration proposal grouped by relation. This is the model's judgement of the
  owner's words, not a code list of relation words. The owner confirms the
  exact lines; an unconfirmed page gets no edge.
- Every relational phrase gets a typed relation, roles included: "supplier" or
  "mentor" take an existing relation that fits, or a new relation type proposed
  through the vocabulary route when none fits. A phrase that describes the
  person rather than how they relate to the owner ("public figure") gets no
  edge. The owner's ruling: "we should make typed enforced ... they can
  introduce a new relationship if no existing is fitting".
- From then on, the skill teaches the agent to write both: the typed relation,
  with the full record of decision 5 when more is known, and the owner's
  words.
- One review family lists the person pages whose field is set and which have no
  relation to the owner's page, as one item per page, and the due state counts
  them as one group. It reads no words. The owner can dismiss a page's item,
  and the dismissal holds until the field's words change, so a role-only page
  is asked about once.

Cost: one migration, two records of one relation, and one review family. Result: the graph follows "my friends", and the owner's
words and the kinship resolution stay as they are.

### Option 2, not chosen: keep the field as it is

The field stays the only record of how a person relates to the owner. The owner
page is an identity only. Typed relations cover people other than the owner.

Cost: none now. The graph still cannot follow "my friends", and a former
relationship stays a word in a string.

### Option 3, not chosen: move everything out and retire the field

The relation part becomes a typed relation, the role part becomes tags, and the
writer refuses new `relationship:` values.

Cost: the owner's own phrasing of a role ("sounding board", "launch tenant")
becomes a bare tag. Kin detail is lost: "mother" and "father" both become
`parent_of`, and "grandmother", "aunt" and "cousin" all become `kin_of`.
"Former" with no date has nowhere to go. The approved kinship resolution reads
only the field, so "my mother" stops resolving until someone rebuilds it on
edges and finds a way to keep the specific kin word.

## Settled decisions

These hold under every option. Each is open to challenge.

### 3. Agents see the owner's page

Bootstrap and `recall_context` report `owner_page` to the owner audience only:
its title and reference, or one of these states.

| State | Meaning | What the agent does |
|---|---|---|
| `unidentified` | No live page is the owner's | Offer to mark the owner's page; write only on confirmation |
| `ambiguous` | Two or more pages claim it | Name the pages; ask the owner which one |
| `unknown` | The identity has not loaded yet | Nothing |

A guest audience gets no `owner_page`. An unknown identity is never shown as
an empty value.

The session bootstrap profile and the adoption section carry the full report,
including the route that sets an unidentified page. Each recall packet carries
a compact form: the state, and the title and reference when identified. The
compact bootstrap core does not carry it, because that core has a fixed size
ceiling; an agent sees the owner's page at its first recall.

The skill teaches the exact lookup: with the owner's page known, `find` with
`relations` and `relation_of` set to that page answers "who are my friends".

### 4. Where the relation is written, and its direction

A person's relation to the owner is a typed relation between that person's page
and the owner's page. The writer puts it on the other person's page, for
example `- friend_of [[Owner name]]`.

- The writer is on that page when it learns about the person.
- The owner's page would otherwise take a write for every new person, and one
  hot page serialises writes.
- When the owner's page is an organization, the relation is one whose
  endpoints accept an organization, such as `works_at` or `member_of`. The
  refusal menu already ranks relations by their endpoints, so a person relation
  such as `friend_of` is not offered.
- A directed relation names the person's end: the mother's page carries
  `parent_of [[Owner name]]`, and a manager's page carries
  `manages [[Owner name]]`. The graph stores one row per edge and no inverse
  row, so a read from the owner's side asks for the relation inbound.

### 5. The full record of a relation

The owner asked that a relation carry everything known about it, not only its
key. A plain bullet (`- friend_of [[Owner name]]`) records a current relation
with nothing more to say. When more is known, a rich unit of a governed kind
carries the relation, and each part of the record has one place:

| Part | Where it goes | Example |
|---|---|---|
| The relation | `relations:` row | `colleague_of: [[Owner name]]` |
| When it started | `as_of`, with `as_of_precision` | `2019-01-01`, `year` |
| When it ended | `until`, with `until_precision` | `2021-06-30`, `month` |
| How we know | an `evidenced_by` or `derived_from` row to the Source | `[[2025-03-14 call notes]]` |
| The owner's own words and detail | the unit body | "former colleague; now a collaborator" |
| How sure the owner is | a separate `## Belief` unit that `assesses` the relation unit | `credence: likely` |

```markdown
## Timeline event
- id: worked-together
- relations: colleague_of: [[Owner name]], evidenced_by: [[2025-03-14 call notes]]
- as_of: 2019-01-01
- as_of_precision: year
- until: 2021-06-30
- until_precision: month

Worked together at a previous employer. The owner calls them "former colleague;
now a collaborator".
```

`as_of` and `until` stay strict ISO dates, so every reader that parses them
today stays safe. The two precision rows say how much of each date is known:

| Precision | Meaning | How a read shows `2021-06-30` |
|---|---|---|
| `day` (default) | The exact day | 30 June 2021 |
| `month` | Only the month; the date is the month's last day for `until`, its first for `as_of` | June 2021 |
| `year` | Only the year; the same rule by year | 2021 |
| `on_or_before` | Only an upper bound; `until` only | ended by 30 June 2021 |

An undated "former colleague" therefore becomes an edge: `until` is the date on
which the owner said it was over, with `until_precision: on_or_before`. Nothing
is invented, and the edge is history because its `until` is past. The closed set
of precisions lives in a core vocabulary pack, and code implements each value;
a vault overlay cannot add values to it.

History follows the precision, through one shared rule that every reader of
`until` applies (`working_set_currency.py`, `dreamer_families.py`, the graph
reader and the `find` relation filter):

| `until_precision` | History from |
|---|---|
| `day` | the day after `until` |
| `month` or `year` | the first day of that month or year |
| `on_or_before` | `until` itself, that day included |

So "it ended this year", recorded today, is history at once, and so is a
"former" relation recorded today.

Every place that shows a unit's dates sends the precision with each date: the
precision rows join the governed unit metadata keys, so working-set provenance
carries them, and `find` unit results add them beside `as_of` and `until`. An
agent therefore says "since 2019", not "since 1 January 2019".

Doubt is its own unit. When the owner is unsure, a `## Belief` unit with
`credence_holder`, `credence` and `assesses: [[#worked-together]]` assesses the
relation unit. The relation itself stays in the dated unit, so it is current or
history by its dates alone; a read shows the belief beside it.

An edge from a rich unit takes the unit's `as_of` and `until` and their
precision. The edge's source is already the unit, so a read that returns the
edge can show the unit's source rows, words and any belief that assesses it.

A relation that changes is two units, not one edited unit: "former colleague,
now friend" is an ended `colleague_of` and a current `friend_of`. A unit that
corrects an earlier one uses the existing unit-level `supersedes` row.

A read treats an edge that the rule above makes history as history: it still
shows on the page, and it is not reported as a current relation. The `find` relation filter
returns such an edge marked as history, so a caller sees both states.

### 6. Kin relations

The core pack adds `parent_of` and `child_of` (inverses) and `sibling_of`
(symmetric), in the `kinship` family. Parent, child and sibling are the kin
relations that an owner names most often. `kin_of` stays for other relatives,
with the detail ("maternal aunt") in the unit body.

### 7. How this meets `resolve-kinship-in-recall`

That change keys owner-relative words on the owner audience and finds the
holder of a role by a whole-value match on `relationship:`. This change does
not depend on it and asks nothing of its registry. Under options 1 and 2 the
field stays, so the kinship resolution keeps working unchanged. Under option 3
the field goes, so that resolution must move to edges, and that work has no
owner yet.

### 8. Capture from passing speech

The owner does not dictate relations. When the owner says "I talked to Elin,
who is Joss's wife", the agent records two edges without being asked:

- Elin's page gets a relation to the owner's page. The sentence shows only that
  they talked, so the relation is `knows`, the fallback relation, ranked after
  every other person relation.
- Elin's page gets `spouse_of [[Joss]]`, a relation between two other people.
  The capture of such edges belongs to the follow-up of
  `type-relations-between-entities`.

Both writes follow the live capture policy, like any other capture. The skill
teaches the owner-side half; the proof plan tests it.

### 9. Teaching and refusals

Under option 1, the People section of the scaffold and the untyped-relation
refusal in `relation_barrier.py` say: write a typed relation to the owner's
page, and keep the owner's words in the `relationship` field. Under option 3
they say only the first part. The exact text follows decision 2.

## Scale

The product targets many users, each with their own vault, which can hold tens
of thousands of pages. The owner reference is one catalogue row, read like
`stance`; the catalogue schema version rises once, so each vault rebuilds its
catalogue once on upgrade. The relation lookup in decision 3 is the existing
`find` filter, which pages its results.

Edge dates are derived when an edge is read: the graph reader already joins
each unit-authored edge to its unit, and copies the unit's dates and precision
from there. The graph schema does not change, and no vault rebuilds its graph.

## Risks

- **A wrong mark.** If the wrong page is marked, every owner relation points at
  it. Mitigation: the mark is written only on the owner's confirmation, and
  bootstrap shows it at the start of every session.
- **Migration size.** A vault with many person pages produces a long proposal.
  The proposal groups pages by proposed relation, so the owner confirms a group
  at once.
- **A relation the evidence does not support.** The agent proposes a relation
  only where the value names one. A value that names only a role proposes
  none, and never `knows` by default. The owner confirms every line.
- **Drift between edge and words (option 1).** A later edit can change the
  words and not the edge. The agent that edits the field also reads the page's
  relations; no code compares them.

## Proof plan

The highest-level check is a real-model run on a fixture vault with an owner
page and a dozen people. It asks "who are my friends", "save that Sam is my
colleague", "save that my sister Noor lives in Oslo", and says in passing "I
talked to Elin, who is Joss's wife". It passes when the
answers follow the typed edges, the saves write `colleague_of` on Sam's page
and `sibling_of` on Noor's, and the passing remark gives Elin's page a relation
to the owner's page without being asked. Unit tests cover the uniqueness refusal, the
`ambiguous` and `unknown` states, a directed kin relation read from the owner's
side, an edge past `until`, an `on_or_before` end, a year-precision date that a
read shows as a year, a belief that assesses a relation unit, and a mark on an
organization page. Under option 1 the run also asks "how is my
mother?" after the migration and passes when the kinship resolution still
finds her.

## Coordination

The owner of `type-relations-between-entities` changes nothing; this change
updates its scaffold text and refusal remediation (task 4). The owner of
`resolve-kinship-in-recall` changes nothing; the field it reads stays.

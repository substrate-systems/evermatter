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

## Decision 1, for the owner: where the identity lives

### Option A: a page field on the owner's person page (recommended)

The owner's person page carries `self: true`. The core `page-fields` pack
declares the field with a new closed role, `identity`. Code reads the role, not
the key.

- The create-entity writer and `edit_note` accept the field only on a person
  page. A write that would give a second live page the field is refused, and
  the refusal names the page that holds it.
- When two live pages carry it after an outside edit or a sync conflict,
  Evermatter reports the identity as `ambiguous` and raises an upkeep finding
  that names both pages. It never picks one.
- The context catalogue indexes the field as it indexes `stance: true`, so a
  request thread reads the owner's page without a scan.
- The mark travels with the page: a move, a rename or a plain Markdown editor
  keeps it.

Cost: one page field, a new closed role in `page-fields`, a catalogue column,
one uniqueness check at write and one finding. It names the owner only. A guest
audience has no page.

### Option B: a vault identity file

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

### Why A is recommended

Each vault has one owner today: a cloud cell serves one owner, and a guest
audience reads but does not author the owner's relations. A covers that with the
least new machinery, and it stays visible where the owner looks. If shared
vaults later need a page per audience, B's file can start with `owner` read
from the marked page, so A does not block B.

Two other places were rejected. Inferring the owner from the global profile or
from a name guesses where a fact belongs. A host setting, like the remote owner
binding, ties vault data to one machine's environment.

## Decision 2, for the owner: the `relationship:` field

A value holds up to three things: a relation to the owner ("friend", "mother"),
a role ("recruiter", "source-author"), and history or context ("former",
"current", "via a friend"). The options differ in where each part goes.

### Option 1: add typed links, keep the owner's words (recommended)

- The field stays, in the owner's own words. It keeps the detail that a
  relation key cannot hold: "mother" and "father" are both `parent_of`, and
  "former colleague" with no date is not a current relation. The approved
  `resolve-kinship-in-recall` keeps reading it, so "my mother" goes on
  resolving.
- Where the value names a relation, Evermatter also writes a typed relation
  between the person's page and the owner's page (decision 4). A "former"
  value with known dates becomes a dated unit (decision 5). A "former" value
  with no date gets no edge; its words stay in the field.
- Which words name which relation comes from one place: the relationship-roles
  registry of `resolve-kinship-in-recall`, whose entries gain a typed relation
  key (decision 7). Code holds no list of relation words.
- A migration proposal lists, for each person page, the relation lines it would
  add. The owner confirms the exact lines; an unconfirmed page gets no edge.
- After the migration, a writer that sets the field on a person page gets the
  proposed relation line back in the response, from the same registry. An
  upkeep finding names a page whose edge and field disagree, such as a
  `friend_of` edge beside "former friend".

Cost: one migration, two records of one relation, and an upkeep check that
keeps them in step. Result: the graph follows "my friends", and the owner's
words and the kinship resolution stay as they are.

### Option 2: keep the field as it is

The field stays the only record of how a person relates to the owner. The owner
page is an identity only. Typed relations cover people other than the owner.

Cost: none now. The graph still cannot follow "my friends", and a former
relationship stays a word in a string.

### Option 3: move everything out and retire the field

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

The skill teaches the exact lookup: with the owner's page known, `find` with
`relations` and `relation_of` set to that page answers "who are my friends".

### 4. Where the relation is written, and its direction

A person's relation to the owner is a typed relation between that person's page
and the owner's page. The writer puts it on the other person's page, for
example `- friend_of [[Owner name]]`.

- The writer is on that page when it learns about the person.
- The owner's page would otherwise take a write for every new person, and one
  hot page serialises writes.
- A directed relation names the person's end: the mother's page carries
  `parent_of [[Owner name]]`, and a manager's page carries
  `manages [[Owner name]]`. The graph stores one row per edge and no inverse
  row, so a read from the owner's side asks for the relation inbound.

### 5. Former relationships and kin detail

A rich unit of a governed kind carries the relation with dates and a body:

```markdown
## Timeline event
- relations: spouse_of: [[Owner name]]
- as_of: 2015-06-01
- until: 2021-03-31

Married in 2015; divorced in 2021.
```

An edge from a rich unit takes the unit's `as_of` and `until`. A read treats an
edge past its `until` date as history: it still shows on the page, and it is
not reported as a current relation. The `find` relation filter leaves out such
an edge unless the caller asks for history.

### 6. Kin relations

The core pack adds `parent_of` and `child_of` (inverses) and `sibling_of`
(symmetric), in the `kinship` family. Parent, child and sibling are the kin
relations that an owner names most often. `kin_of` stays for other relatives,
with the detail ("maternal aunt") in the unit body.

### 7. How this meets `resolve-kinship-in-recall`

That change keys owner-relative words on the owner audience and finds the
holder of a role by a whole-value match on `relationship:` through its
relationship-roles registry. This change adds one optional attribute to that
registry's entries: the typed relation key that the word stands for, from the
person's side (`mother` names `parent_of`). A role-only entry names none. The
attribute is the only source that the migration and the writer response in
option 1 use. This change adds the attribute itself if that change has not.

Under options 1 and 2 the kinship resolution keeps reading the field and needs
no change. Under option 3 it must move to edges, and that work has no owner yet.

### 8. Teaching and refusals

Under option 1, the People section of the scaffold and the untyped-relation
refusal in `relation_barrier.py` say: write a typed relation to the owner's
page, and keep the owner's words in the `relationship` field. Under option 3
they say only the first part. The exact text follows decision 2.

## Scale

The product targets many users, each with their own vault, which can hold tens
of thousands of pages. Under option A the owner reference is one catalogue row,
read like `stance`. The relation lookup in decision 3 is the existing `find`
filter, which pages its results.

Edge dates (decision 5) change the graph schema: `graph_edges` has no date
columns today. The change bumps the graph sidecar's schema version, and each
vault rebuilds its graph once on upgrade. The proof plan measures that rebuild
on a generated vault of production size.

## Risks

- **A wrong mark.** If the wrong page is marked, every owner relation points at
  it. Mitigation: the mark is written only on the owner's confirmation, and
  bootstrap shows it at the start of every session.
- **Migration size.** A vault with many person pages produces a long proposal.
  The proposal groups pages by proposed relation, so the owner confirms a group
  at once.
- **A relation the evidence does not support.** The migration proposes a
  relation only where a registry entry maps the value to one. A value that
  names only a role proposes none, and never `knows` by default.
- **Drift between edge and words (option 1).** The upkeep finding catches a
  page whose edge and field disagree; the owner settles it.

## Proof plan

The highest-level check is a real-model run on a fixture vault with an owner
page and a dozen people. It asks "who are my friends", "save that Sam is my
colleague", and "save that my sister Noor lives in Oslo". It passes when the
answers follow the typed edges, and the saves write `colleague_of` on Sam's page
and `sibling_of` on Noor's. Unit tests cover the uniqueness refusal, the
`ambiguous` and `unknown` states, a directed kin relation read from the owner's
side, and an edge past `until`. Under option 1 the run also asks "how is my
mother?" after the migration and passes when the kinship resolution still
finds her.

## After the choice

The deltas for decisions 1 and 2, and `tasks.md`, follow the owner's choice.
Tell the owner of `type-relations-between-entities` and the owner of
`resolve-kinship-in-recall` when the choice lands.

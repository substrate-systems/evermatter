## MODIFIED Requirements

### Requirement: Bounded role lanes and the working-memory packet
For each resolved anchor the operation SHALL select context roles per the
`context-roles` capability and run one bounded lane per selected role over existing
primitives only: semantic units filtered by category within the anchor neighbourhood,
Records collection items for collections claiming the anchor, active Planning items
linked to the anchor, entity or profile page facets, `graph_context` under a
traversal profile from resolved anchors at depth at most 2 (depth 1 from `partial`
anchors), and evidence pointers. The packet SHALL contain `anchors[]` (ref, title,
kind, status, evidence), `roles[]`, `units[]` (ref, role, text of at most 360
characters cut only at a boundary that leaves no unclosed wikilink, lifecycle,
updated, provenance), `pointers[]` (ref, title, why), `current_state[]` (anchor,
source, as_of, `statement` of at most 200 characters stating the observed status in
the source's own words), `missing[]` (role, reason), `ambiguity[]`,
`budget {limit_chars, used_chars}`, `generation {roles_hash}` (and, for the owner,
`index_generation`, which advances on every write, and `freshness_key`, which counts and
digests every file in the vault; neither is returned to another audience, whose continuity
token carries generation 0) and `abstained`. `used_chars` SHALL count every prose field of the
packet (unit text, `current_state[].statement`, pointer title and why) and SHALL
never exceed `max_chars`. Units SHALL be emitted before pages, pages beyond the
budget SHALL become pointers, and a superseded unit SHALL be marked `superseded`
with its active successor named rather than presented as current. A lane that
reaches its read limit before exhausting the anchor neighbourhood SHALL report
`missing[] {role, reason: "lane_truncated"}`, and a lane whose items fit neither as
units nor as pointers within `max_chars` SHALL report `missing[] {role, reason:
"budget"}`; an item the egress guard removes because it names material released to
the caller at a notice level SHALL be reported as `missing[] {role, reason:
"withheld"}` once per affected section without naming the item, where `role` holds the
packet section name (`anchors`, `units`, `pointers`, `current_state`) rather than a
context role. Material withheld at L0 SHALL be omitted exactly as absent material is:
no marker, and a packet whose every anchor it removed abstains as `unresolved`. The packet SHALL NOT carry the
`due_state` block and SHALL NOT read or advance the due-state emission ledger; recall
remains the only `due_state` carrier.

#### Scenario: Budget holds under a large neighbourhood
- **WHEN** the selected lanes yield more candidate text than `max_chars`
- **THEN** the packet's `used_chars` is at most `max_chars`, units are kept in role
  priority order, and the overflow is represented only as pointers

#### Scenario: Superseded knowledge is marked
- **WHEN** a role lane yields a unit whose page carries `status: superseded` and a
  `superseded_by` target
- **THEN** the unit either is omitted in favour of the successor's unit or appears with
  `lifecycle: superseded` and `provenance.superseded_by` set; it is never emitted as
  active

#### Scenario: Current state comes from Records first
- **WHEN** a resolved resource anchor is claimed by a Records collection whose latest
  item that names the resource states its status
- **THEN** `current_state[]` carries that status as `statement` with `source: records`
  and the item's `observed_on`, and the `current_state` role lane does not substitute
  an older prose note for it

#### Scenario: A newer row about another thing gives no state
- **WHEN** the latest item of the claiming collection names a different subject in the
  fields that the collection declares for it, or the collection declares none
- **THEN** that item's status, place and date are not attached to the resource
- **AND** the latest item that names the resource, if there is one, is used instead

#### Scenario: A list that claims the thing and ties no item to it gives no state at all
- **WHEN** no item of the claiming collection ties to the resource through a declared
  subject field: none names it, one names it only in another field, the collection holds
  no item, or it cannot be read now
- **THEN** the resource gets no current state, from this collection or from its page or a
  neighbour, whatever their dates

#### Scenario: A key is the title with hyphens
- **WHEN** the subject of an item is a key such as `loft-boiler` and the resource's title
  or alias is "Loft boiler", or the other way round
- **THEN** the item ties to the resource

#### Scenario: The claiming list is withheld from the caller
- **WHEN** the caller may not read the collection that claims the resource
- **THEN** the resource gets the current state that it has where no collection claims it

#### Scenario: A key of several fields ties no item
- **WHEN** the collection declares no subject and no presentation title, and its natural
  key has more than one field besides a date
- **THEN** no item of it is tied to the resource, and the resource gets no current state

#### Scenario: A newer item whose subject cannot be read
- **WHEN** the subject of an item newer than the resource's item is empty or withheld
- **THEN** the resource gets no current state

#### Scenario: A list longer than the items read gives no older state
- **WHEN** none of the items that were read ties to the resource and the collection holds
  more items than that
- **THEN** the resource gets no current state, not even an older one from its page

#### Scenario: A collection's own state shows whose row it is
- **WHEN** the resolved anchor is the Records collection itself, and it may hold rows
  about more than one thing
- **THEN** the statement shows the state and, before it, the row's value in the field
  that says whose a row is, where the collection has one

#### Scenario: A collection is about one thing
- **WHEN** the collection dates its rows, and it holds one row for the caller, or its
  title holds the name of the thing that its newest row is about and each row that the
  caller may read is known to be about that thing
- **THEN** the statement shows the state alone

#### Scenario: A truncated lane is reported, not hidden
- **WHEN** a role lane's read limit is reached while in-neighbourhood units remain
- **THEN** `missing[]` carries `{role, reason: "lane_truncated"}` for that lane

#### Scenario: Activation never consumes the due-state emission
- **WHEN** `activate_context` is called and `ask_memory` is then called on the same
  vault in the same process with a due-state block pending
- **THEN** the `ask_memory` response carries the same `due_state` block it would have
  carried had `activate_context` not been called

#### Scenario: Abstained packet injects nothing
- **WHEN** the turn is `unresolved`
- **THEN** `units`, `pointers` and `current_state` are empty and `budget.used_chars`
  is 0

#### Scenario: L0 material is omitted as absent material is
- **WHEN** the egress guard removes an item that names a page withheld from the
  caller at L0
- **THEN** `missing[]` carries no `withheld` marker for it, and a packet whose every
  anchor was removed abstains with `abstention.reason = "unresolved"`

# context-activation Specification

## Purpose
Turn a raw user turn into the minimum sufficient working-memory packet for a fresh agent, without the agent formulating a recall query: a read-only `activate_context` operation resolves anchors from a derived activation index on categorical evidence, abstains when the turn is unresolved or ambiguous, runs bounded role lanes over existing primitives, and serves a budgeted, provenance-bearing packet through the same governance release plane as recall while leaving `ask_memory` and `find` byte-identical.

## Requirements

### Requirement: Read-only activation operation
The product SHALL expose a read-only operation `activate_context` that accepts a raw
user turn (`turn`, non-empty text), an optional `max_chars` (default 6000, clamped
to 500..8000), an optional declared `purpose`, and an optional `include_timings`
flag, and returns a working-memory packet. The operation SHALL be reachable over the
same leaf function on MCP, the CLI (`exomem activate "<turn>"`) and the personal REST
facade (`/api/activate_context`). It SHALL perform no vault write, SHALL NOT change the
hits, ordering or envelope of `ask_memory`/`find` for any input, and SHALL run no model
other than the retrieval scorers ordinary recall already runs.

#### Scenario: Same packet on every door
- **WHEN** the same turn is submitted through MCP, the CLI and the REST facade against
  the same vault state and index generation
- **THEN** the three responses carry the same anchors, roles, units, pointers and
  budget accounting

#### Scenario: Ordinary recall is untouched
- **WHEN** `ask_memory` is called with any arguments before and after this change is
  installed and the activation index exists
- **THEN** its hits, ordering and envelope are byte-identical

#### Scenario: Kill switch abstains without building
- **WHEN** `EXOMEM_DISABLE_WORKING_SET` is set in the server process
- **THEN** `activate_context` returns a packet with `abstained: true` and
  `abstention.reason = "disabled"`, no activation index is created or opened, and the
  tool remains on the surface so the tool-surface digest is independent of the switch

### Requirement: Derived activation index
The product SHALL maintain an activation index as a disposable derived sidecar under
the machine-local state root, built only from governed structure: entity pages (title,
`aliases`, entity type, attributes), hub pages outside the immutable raw-material
folders (`Sources/`, `Evidence/`), `Products/` and `Systems/` pages,
active Planning items (title, kind, tags, execution pointer), Records collection
manifests (title, item schema field names, `claims`), and project keys. Each anchor
row SHALL carry a canonical ref, an anchor kind, a lifecycle, a structural signature
extracted without any generative model, alias/lexical terms, an optional signature
embedding produced by the configured embedding backend, typed link summaries and the
index generation. The index SHALL be rebuildable from the vault alone, SHALL be updated
incrementally on the recall freshness checkpoint with a write-generation token, SHALL
never be read by ordinary recall lanes, and SHALL never be treated as canonical truth.

#### Scenario: Rebuild equals incremental
- **WHEN** an index built incrementally across a sequence of vault writes is compared
  with an index rebuilt from scratch at the final vault state
- **THEN** the two contain the same anchor rows, aliases, categories and links, and the
  same signature text

#### Scenario: Missing index is built or reported, never faked
- **WHEN** `activate_context` is called and no index exists for the vault
- **THEN** the unmanaged runtime builds it inline within the request budget, while a
  managed runtime schedules a single-flight background build and returns a packet with
  `abstained: true` and `abstention.reason = "index_warming"` for that request only

#### Scenario: Structured items stay out of recall
- **WHEN** a Planning item or Records item exists in the vault
- **THEN** it may appear as an activation anchor, but the activation index does not
  make it a candidate of `ask_memory`

### Requirement: Categorical anchor evidence and resolution
Anchor candidates SHALL carry only categorical evidence kinds. Contact kinds —
`exact_alias`, `lexical_overlap`, `vector_band`, `claims_match` and `retrieval` —
establish that the turn reached the anchor; qualifier kinds — `category_match`,
`graph_corroboration` and `usage_prior` — strengthen an anchor the turn already reached
and SHALL never create a candidate on their own. No float score SHALL appear in the
packet. An anchor SHALL resolve as `resolved` when it carries `exact_alias` or at least
two independent kinds other than `usage_prior`, at least one of them a contact kind; as
`partial` when it carries exactly one kind other than `usage_prior`; the turn SHALL be
`ambiguous` when two or more resolved anchors of the same anchor kind share no anchor
neighbour and neither is a neighbour of the other, where an anchor's anchor
neighbourhood is the set of its typed-link neighbours that are themselves anchors in
the activation index (resolved anchors of different kinds are complementary; a shared
page that is not an anchor, reached by alias or otherwise, never makes two anchors
complementary; a direct typed link between the two always does; project-key anchors
have no page, so they can neither bridge two anchors nor be anyone's neighbour, and two
resolved project anchors are therefore trivially competing); otherwise,
when no anchor is `resolved`, the turn SHALL be `unresolved` and the operation SHALL
abstain with an empty packet. Lexical overlap SHALL ignore stopwords, and turn tokens
SHALL keep their order and repetitions for n-gram construction so that two anchors
sharing a word in their names can both receive `exact_alias` from one turn. `usage_prior` SHALL only break ties between
otherwise equal candidates and SHALL never contribute to the two-kinds rule.
`claims_match` SHALL be computed with the existing collection-claims routing and
`graph_corroboration` SHALL count a typed edge between two candidates even when both
already appear in ordinary recall.

#### Scenario: Two kinds resolve a resource anchor
- **WHEN** a turn mentions a resource whose profile page title matches lexically and
  whose Records collection claims cover the turn's terms
- **THEN** the anchor resolves with evidence `[lexical_overlap, claims_match]`

#### Scenario: Ambiguous domain is reported, not guessed
- **WHEN** a turn's terms resolve two hub anchors whose anchor neighbourhoods share no
  anchor
- **THEN** the packet status is `ambiguous`, both anchors are listed under
  `ambiguity` with their neighbourhood sizes, and no role lane runs for either

#### Scenario: Two directly linked anchors are complementary, not competing
- **WHEN** a turn resolves two same-kind anchors and one of them links the other
- **THEN** the packet is not `ambiguous`, both anchors are served, and both carry
  `graph_corroboration`

#### Scenario: A shared boilerplate page does not suppress ambiguity
- **WHEN** two same-kind resolved anchors both link one page that is not an anchor,
  for example a handbook reached through a short alias, and share no anchor neighbour
- **THEN** the packet status is still `ambiguous`

#### Scenario: Two names sharing a word both resolve
- **WHEN** a turn names two anchors whose names share a word, such as "Alpha
  Initiative and Beta Initiative"
- **THEN** both anchors carry `exact_alias`

#### Scenario: Negative twin abstains
- **WHEN** a turn is lexically similar to an anchor's domain but carries no alias, no
  claims coverage and no corroborating kind
- **THEN** no anchor is `resolved`, the packet is `abstained: true` with
  `abstention.reason = "unresolved"`, and `units` and `pointers` are empty

#### Scenario: Usage never resolves
- **WHEN** a candidate carries only `usage_prior` and `vector_band`
- **THEN** it is at most `partial`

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
  item states the resource's status
- **THEN** `current_state[]` carries that status as `statement` with `source: records`
  and the item's `observed_on`, and the `current_state` role lane does not substitute
  an older prose note for it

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

### Requirement: Governance and egress
Every lane SHALL run under the governance release plane that `find` uses, and every
served packet SHALL be passed through an egress guard that receives the same release
object as hit projection, so that no anchor, unit, pointer, provenance string,
`missing[]` entry or `current_state` entry names a withheld page, including inside
wikilink syntax in `units[].text` and `current_state[].statement`. The guard SHALL
run whether or not the `retrieval` evidence was available: a recall failure degrades
one evidence kind and never bypasses the guard, and a failure of the release plane
itself SHALL abstain rather than serve. The declared `purpose` SHALL be honoured
exactly as it is for recall and SHALL never enter ranking or a cache key.

#### Scenario: Recall failure does not bypass the guard
- **WHEN** an active policy withholds a page from the caller's audience and the
  internal recall call raises
- **THEN** the packet is still guarded and names nothing from the withheld page

#### Scenario: A permitted wikilink in prose survives the guard
- **WHEN** a permitted unit's text contains a wikilink to a page the caller's audience
  may read, or to a page that does not exist
- **THEN** the unit is served unchanged; only a wikilink to a withheld page drops it

#### Scenario: Withheld page never leaks through unit prose
- **WHEN** a permitted unit's text contains a wikilink to a page withheld from the
  caller's audience, spelled by filename stem, by page title, by any frontmatter
  alias of the page, with a display alias (`[[page|label]]`) or with a heading
  (`[[page#section]]`), in any Unicode form of that spelling the page-name map
  resolves
- **THEN** the served packet contains no reference to that page in any unit's text,
  and the match is made on the spelling the prose actually contains, never only on
  a normalised form of it

#### Scenario: An ungoverned vault never depends on the activation sidecar for release
- **WHEN** no governance policy is active, no page is withheld and the packet carries
  prose wikilinks
- **THEN** the guard serves the packet without consulting the page-name map, and a
  sidecar fault cannot abstain the read

#### Scenario: Withheld page never leaks through provenance
- **WHEN** a governed audience withholds a page that is a typed neighbour of a resolved
  anchor
- **THEN** the packet contains no reference to that page in any field, and the anchor's
  `graph_corroboration` evidence, if it depended on that page, is dropped

### Requirement: Freshness and caching
Packets SHALL be keyed on the recall freshness key, the activation index generation,
the role-registry hash and a digest of the retrieval refs the release plane admitted
for the request, so that a packet compiled with one audience's retrieval evidence is
never served to another. When the index generation is behind the freshness
checkpoint, the operation SHALL either refresh the index within the request budget or
mark the packet `generation.index_stale: true`; it SHALL never serve a packet whose
generation block misreports the index generation it was built from.

#### Scenario: One audience's packet is never served to another
- **WHEN** two requests share turn, `max_chars`, freshness key, index generation and
  roles hash but the release plane admitted different retrieval refs for them
- **THEN** the second request is compiled from its own retrieval refs, not served the
  first request's cached packet

#### Scenario: Write invalidates a cached packet
- **WHEN** a packet was served and a governed write then adds an alias to an entity
  named in the next turn
- **THEN** the next call reflects the new alias and reports a newer
  `index_generation`

### Requirement: Instrumentation and latency bound
The operation SHALL record timing spans `working_set.index`, `working_set.resolve`,
`working_set.roles`, `working_set.lanes.<role>` and `working_set.budget` under the
existing timings collector, SHALL satisfy `sum(stages) <= total_ms`, and the CI latency
gate SHALL bound a warm activation on the model-free synthetic corpus by an absolute
ceiling and by a 2,000→8,000-note scaling ratio, both pinned in the gate alongside
the referents ceilings.

#### Scenario: Stages partition the total
- **WHEN** `activate_context` runs with `include_timings=true`
- **THEN** every recorded stage is a registered interval and the stages sum to at most
  the reported total

### Requirement: Surface parity and pins
The tool SHALL be present on the canonical MCP surface, the CLI and the REST facade
with one documented contract; the schema fidelity fixture, both tool-surface digests,
the hosted plugin and candidate trees, `docs/capabilities.md`, the README tool table
and the skill scaffold SHALL be regenerated in the same change, and the scaffold
no-leak gate SHALL pass.

#### Scenario: Schema fixture matches the served surface
- **WHEN** the schema fidelity test runs after this change
- **THEN** the served tool list and the pinned fixture agree and include
  `activate_context`

### Requirement: Activation resolves a turn over the caller's view

For a caller other than the owner under a governed policy, anchor resolution SHALL use
the catalogue a vault without the pages withheld from that caller would hold. The
anchors a turn's words can reach (by name, alias, derived short name or name term)
SHALL be decided before evidence is assembled; name-term counts SHALL count visible
owners only, stopping once a term is common among them; a derived short name retired
only by a withheld anchor SHALL be restored; and an anchor reached only by other
evidence SHALL be decided before resolution. Only those anchors SHALL be decided, so
the request stays within the activation path's filesystem ceilings. Such a caller's
packet SHALL be neither served from nor stored in the packet cache. The owner's
resolution, packets and cache SHALL be unchanged.

#### Scenario: A withheld anchor shares a visible anchor's name
- **WHEN** a withheld anchor shares a visible anchor's title or alias, retires its
  derived short name, makes a turn word common, or is the only anchor a turn names
- **THEN** a restricted caller's packet is byte-identical to the packet from a vault
  without the withheld anchor, and never abstains as `withheld`

### Requirement: A band resolution on an ordinary word yields to a different carried page
A turn's band resolution is yieldable when every anchor the turn resolved carries
`vector_band`, would be at most `partial` without it, and was reached through name
words that are all in a cased script and that the turn never writes with an initial
capital, in a turn that carries a casing signal. A turn carries a casing signal when
it writes at least one cased word with an initial capital and at least one cased word
without one; a sentence-initial capital counts. A name word the turn writes with an
initial capital anywhere, sentence start included, or writes in a script with no
case, names the anchor, and that resolution SHALL NOT yield. A turn with no casing
signal (all lower case, all capitals, or every word capitalised) SHALL NOT yield. For a yieldable
turn that is not referential and names no agent-chosen anchor, the operation SHALL ask
the retrieval carry for the pages the turn names. When the carry names exactly one
dominant page that is not one of the band-resolved pages, and a carried packet can be
built from that page, the operation SHALL serve that carried packet, the one the same
turn gets with semantic evidence off. In every other case — the carry names one of
the band-resolved pages, several pages or none, cannot run, or its page yields no
carried packet — the band's resolution SHALL stand outside the explicitly scoped
subject-request exception below. A turn with any anchor resolved without `vector_band` SHALL NOT ask the
carry for this purpose, and the rule SHALL NOT change which evidence kinds resolve an
anchor outside that exception.

For a bounded possessive subject/property request recognized under the existing
context-activation scope contract, activation SHALL evaluate the affected ordinary-word
band candidate locally. If it lacks independent subject contact and meets the existing
name/casing protections, it SHALL remain at most partial before packet branching,
whether or not rival material survives. An independently resolved anchor elsewhere
SHALL retain its status and SHALL NOT restore that weak candidate. Independently
named pages retain their ordinary admission; property-clause-only body contact must
pass the subject-scoped admission predicate. This exception SHALL NOT widen
retrieval-only identity resolution or veto protected multilingual names.

#### Scenario: A scoped conversion request does not substitute another object's facts
- **WHEN** a turn with a casing signal asks to convert one object's target temperature,
  that object's page has only the yieldable ordinary-word band evidence, and another
  object's settings page shares the conversion words without subject admission
- **THEN** the weak equipment candidate is not `resolved`, the unrelated settings and
  their prose pointers are not served, and both evidence arms preserve honest
  partial/unresolved subject status rather than substituting saved facts

#### Scenario: An independent anchor does not restore a weak property candidate
- **WHEN** that scoped request also independently names another project or page
- **THEN** the independently named context survives while the affected ordinary-word
  band candidate remains at most partial

#### Scenario: A rare name is not vetoed by an incidental phrase
- **WHEN** a German or Russian turn names an anchor by a capitalised rare name
  ("Quillmere", "Pellimore"), the turn clears the band against it, and an unrelated
  ordinary note shares a phrase with the turn that the retrieval carry names
- **THEN** the anchor resolves on `rare_term` + `vector_band`, the carry is not asked,
  and with semantic evidence off the anchor is not `resolved`

#### Scenario: A name in a script with no case is not vetoed
- **WHEN** a Japanese turn names an anchor inside a compound ("白樺小屋") and the turn
  clears the band against it
- **THEN** the anchor resolves on `rare_term` + `vector_band` whatever other page
  shares words with the turn

#### Scenario: An unscoped carried page that yields nothing does not cost the band's page
- **WHEN** a yieldable turn's retrieval carry names one different page, but the carry's
  lanes read nothing off that page and no recognized subject/property request applies
- **THEN** the band-resolved page stays `resolved` and the packet is built from it

#### Scenario: The carry names the band's own page, several pages or none
- **WHEN** a yieldable turn's retrieval carry names the page the band resolved, two or
  more pages, or none, outside the recognized subject/property exception
- **THEN** the band's resolution stands

#### Scenario: An anchor resolved on its own words is not yieldable
- **WHEN** a turn resolves one anchor on `exact_alias` and another on `rare_term` +
  `vector_band`
- **THEN** the carry is not asked for this rule and both anchors keep their status

#### Scenario: Known limit: a turn with no casing signal never yields
- **WHEN** the same unit-conversion turn is typed entirely in lower case ("can you
  convert the grill's target temperature from fahrenheit to celsius?")
- **THEN** the turn carries no casing signal, the band's resolution is not yieldable,
  and the equipment page resolves on `rare_term` + `vector_band` exactly as it did
  before this requirement

### Requirement: A spaced closed compound reads as its closed word
The resolver SHALL join each pair of adjacent non-stopword tokens in one clause into a turn term, unless exactly one of the two tokens is capitalised inside a sentence. A join SHALL never be a turn phrase, so it SHALL never earn `exact_alias` on its own. When a join equals a name term of any indexed anchor the caller can see, whether or not the turn reached that anchor, the resolver SHALL treat the two tokens as that word: neither token SHALL, as a single word, earn `exact_alias`, `lexical_overlap` or `rare_term` for any anchor through that occurrence. A longer phrase that contains the tokens SHALL keep its evidence. A token that the turn also writes outside such a join SHALL keep its own evidence. The same reading SHALL apply to earlier conversation entries. A carried page's title SHALL consume halves against the title's own words. The audience decision for a non-owner reader SHALL read the same turn terms, joins included, as candidate matching, so its name-term counts leave out withheld owners of a join.

#### Scenario: A compound written with a space does not name an anchor keyed on its half
- **WHEN** a turn writes "home work tracker" and the vault holds a project named "Home" and an anchor named "Homework Tracker"
- **THEN** the project is not a candidate and the tracker resolves

#### Scenario: A half written on its own keeps its anchor
- **WHEN** a turn writes "home" on its own and also writes "home work"
- **THEN** the project named "Home" keeps `exact_alias`

#### Scenario: A capitalised name beside a compound half keeps its anchor
- **WHEN** a turn writes "the book Mark lent me" and the vault holds a person named "Mark" and a project named "Bookmark Sync"
- **THEN** the person keeps `exact_alias`

#### Scenario: An earlier entry's compound is read against the whole catalogue
- **WHEN** an earlier user entry writes "home work tracker" and the current turn reaches only the project named "Home"
- **THEN** the entry does not name the project

#### Scenario: A withheld anchor reached only through a join is decided
- **WHEN** a non-owner reader's turn reaches a withheld anchor only through a join
- **THEN** the audience decision withholds that anchor and leaves it out of the join's name-term count

### Requirement: The turn slice follows the conversation
In `maps` mode, the turn slice's anchors compile SHALL receive the request's `conversation` and `trigger`, and SHALL apply the conversation-aware activation contract to them as the `anchors` packet does. It SHALL receive no continuity refs, no `anchor` and no attribution, and SHALL NOT mint a token, learn or record heat. A slice lead that the conversation reached SHALL carry the `conversation` evidence kind, and a lead whose cue the user did not speak SHALL carry the `origin` (`focus` or `conversation`) that the anchors packet gives it. The conversation SHALL NOT change the map. For a restricted caller, the compile SHALL read the conversation's refs and entries over the caller's view. The slice's description SHALL say that the block holds what the turn and its conversation reached, with the evidence, and that it is not checked for relevance.

#### Scenario: A follow-up reaches the subject of an earlier turn
- **WHEN** an earlier user entry names the invented anchor "Pelican Ledger", and the follow-up turn reaches "Pelican Ledger" only by one contact kind that alone gives `partial`
- **THEN** the slice lists "Pelican Ledger" as `resolved`, with the `conversation` evidence kind
- **AND** the same turn without `conversation` lists it as `partial`

#### Scenario: An anaphoric follow-up is carried from the conversation
- **WHEN** the newest earlier user entry resolves "Pelican Ledger", and the follow-up turn points back with no words of its own subject
- **THEN** the slice lists "Pelican Ledger" as `partial` with evidence `[conversation]`
- **AND** the same turn without `conversation` gives a slice without "Pelican Ledger"

#### Scenario: A lead reached by the agent's focus says so
- **WHEN** a turn reaches nothing by its own words, and `conversation.focus` names the invented anchor "Pelican Ledger"
- **THEN** the slice lists "Pelican Ledger" with `origin: "focus"`
- **AND** a lead that the turn's own words reached carries no `origin`

#### Scenario: A conversation that names a withheld page changes no byte for a restricted caller
- **WHEN** a restricted caller's conversation names an anchor and a page that are withheld from it, in a vault and in its twin that lacks them
- **THEN** the two packets that the caller receives are byte-identical

#### Scenario: The slice compile writes nothing
- **WHEN** a `maps` request carries a `conversation` and a continuity token
- **THEN** the slice compile writes no session, heat or learning record; the final maps response may append private composed metadata under served-context-record

### Requirement: A maps packet reports its continuity inputs
In a served `maps` packet, `generation.conversation` SHALL be the state that the turn slice's compile computed for the request's `conversation`. When no slice compile reads the conversation, it SHALL be `absent`. `generation.continuity` SHALL be `absent` when the request carries no token, `applied` when the token carries a map generation and was minted under the serving role registry and conventions, and `stale` for any other token. `generation.continuity_thread` SHALL be `absent`.

#### Scenario: A token reads applied after the map moves
- **WHEN** a caller passes the token of its last `maps` packet after a vault write changed the map generation
- **THEN** `generation.continuity` is `applied`, and the map is sent in full

#### Scenario: A token without a map generation reads stale
- **WHEN** a `maps` request carries a token that cannot be decoded, an `anchors` token with no map generation, or a token minted under other conventions
- **THEN** `generation.continuity` is `stale`

#### Scenario: With the slice off, the conversation is not read
- **WHEN** `EXOMEM_ACTIVATION_TURN_SLICE` is `off` and the request carries a `conversation`
- **THEN** `generation.conversation` is `absent`, and the packet omits the turn slice

### Requirement: Shared index collection preserves caller boundaries
The shared working-set index SHALL collect owner-derived inputs inside the existing internal-producer scope, limited to collection in its write path. The scope SHALL restore the prior principal and disclosure collector on success and failure. It SHALL NOT replace authorization held by an active operation. External reads SHALL retain caller-view filtering, disclosure and historical admission.

#### Scenario: Maintenance collects governed inputs
- **WHEN** an internal index rebuild or update collects governed records
- **THEN** it retains the shared inputs without creating a caller disclosure audit event
- **AND** subsequent external reads still apply caller authorization and emit their required disclosure

#### Scenario: An active restricted operation cannot become the producer
- **WHEN** a restricted caller's active operation reaches shared index collection
- **THEN** the existing authorization mismatch refusal remains authoritative
- **AND** the operation cannot publish an owner-derived sidecar through elevated caller authority

#### Scenario: Collection fails
- **WHEN** shared input collection raises an exception
- **THEN** the prior principal and disclosure collector are restored

### Requirement: Packet modes
Activation SHALL serve one of two packet modes, `anchors` and `maps`, selected by the process setting `EXOMEM_ACTIVATION_PACKET`. `maps` is the default: when the setting is absent or holds another value, activation SHALL serve `maps`. The value `anchors` SHALL restore the `anchors` packet.
- These requirements SHALL bind both modes:
  - "Read-only activation operation", including the kill switch, which disables both modes;
  - "Derived activation index";
  - "Governance and egress";
  - "Freshness and caching";
  - "Instrumentation and latency bound";
  - "Surface parity and pins";
  - "Activation resolves a turn over the caller's view".
- These requirements SHALL bind `anchors` mode only:
  - "Categorical anchor evidence and resolution";
  - "A band resolution on an ordinary word yields to a different carried page";
  - the packet shape of "Bounded role lanes and the working-memory packet".
- The two resolution requirements above ("Categorical anchor evidence and resolution" and the band requirement) SHALL also bind the turn slice, because its leads are what the anchors compile selects.
- The role lanes' bounds and lifecycle rules SHALL also bind profiles that are compiled through those lanes.
- The `continuity` and `conversation` contracts of the conversation-aware activation and continuity capabilities, and the retrieve-inject-hook rendering contract, SHALL bind `anchors` mode. `maps` mode SHALL follow "The maps packet". The `conversation` contract SHALL also bind the turn slice, as "The turn slice follows the conversation" states.

#### Scenario: The default mode is maps
- **WHEN** `EXOMEM_ACTIVATION_PACKET` is absent, or holds a value other than `anchors` or `maps`
- **THEN** activation serves the `maps` packet

#### Scenario: The setting restores the anchors packet
- **WHEN** `EXOMEM_ACTIVATION_PACKET` is `anchors`
- **THEN** activation serves the `anchors` packet and no map

#### Scenario: The kill switch disables both modes
- **WHEN** the working-set kill switch is set and `EXOMEM_ACTIVATION_PACKET` is `maps`
- **THEN** activation returns the disabled abstention and no map

### Requirement: The maps packet
In `maps` mode, activation SHALL return the map, its generation, the budget report, and the same governance and generation metadata as an `anchors` packet. It SHALL NOT call a model other than retrieval scorers, or write to the vault. It SHALL NOT resolve anchors, except for the turn slice, which the setting `EXOMEM_ACTIVATION_TURN_SLICE` turns off and which "The turn slice" governs. The map, any attached profile and the turn slice SHALL share the request's `max_chars` cap. The cap SHALL charge the packet's prose: the map's description line, one rendered line for each map and slice item, and the overflow line. It SHALL NOT charge structure fields: refs given as fields, paths, profile routes, topics, dates, the generation blocks, the continuity token and timings. The budget report SHALL carry `serialized_chars`, the length of the packet's compact JSON form without that field. A map item SHALL omit `topics` when it is empty and `lifecycle_class` and `state` when they have no value. The map's description SHALL name the read call for a map ref. When the owner's map inputs changed after an earlier map for the same owner was built, activation MAY serve that earlier map marked `stale: true`, with `generation.index_stale: true` and the index generation it was built from, and SHALL then rebuild the map off the request thread. A restricted caller's map SHALL NOT be served from an earlier build. A vault with no context-catalogue entries visible to the caller SHALL return an empty map with the reason `empty`. The `continuity` token SHALL carry the map generation, so that a caller can tell when its map is outdated, and SHALL NOT encode anchors. When a request carries a `continuity` token from a `maps` packet whose map generation equals the generation of the map that activation would serve to that caller, the map block SHALL carry its ref, generation, stale flag, `unchanged: true` and a one-line description, and no items. `conversation`, `focus` and `trigger` SHALL NOT change the map, and neither SHALL the turn: the turn, its conversation and its trigger change only the turn slice. A `maps` packet SHALL carry the `episode_due` advisory under the same conditions as an `anchors` packet. The call ledger SHALL record the released-item count of a `maps` packet as unknown, not zero, because a map response carries no per-page basis to count.

#### Scenario: An empty vault returns an empty map
- **WHEN** no context-catalogue entry is visible to the caller
- **THEN** the packet carries an empty map with the reason `empty`

#### Scenario: The map fits the budget
- **WHEN** the caller sets `max_chars`
- **THEN** the map and any attached profile together fit within it

#### Scenario: The budget charges prose and reports the serialized size
- **WHEN** activation serves a `maps` packet for `max_chars` 8,000
- **THEN** `budget.used_chars` is at most 8,000 and counts only the prose lines
- **AND** `budget.serialized_chars` equals the length of the packet's compact JSON form without that field

#### Scenario: An unchanged map is not sent again
- **WHEN** a caller passes the `continuity` token of its last `maps` packet and the map it would be served has the same generation
- **THEN** the map block carries `unchanged: true` and no items
- **AND** a call with no token, or with a token of an older generation, receives the full map

#### Scenario: A write does not hold the owner's activation
- **WHEN** the owner's map was built and a vault write then changes its inputs
- **THEN** the next activation serves the earlier map with `stale: true`, `generation.index_stale: true` and the index generation it was built from
- **AND** after the rebuild finishes, an activation serves the new map with `stale: false`

#### Scenario: Conversation does not change the map
- **WHEN** two `maps`-mode calls differ only in `conversation`
- **THEN** both return the same map

#### Scenario: With the setting off, the packet is unchanged
- **WHEN** `EXOMEM_ACTIVATION_TURN_SLICE` is `off`
- **THEN** the `maps` packet carries no `turn_slice` block and is the packet that the packet mode alone gives for the same vault and turn

#### Scenario: The episode advisory rides on a map
- **WHEN** the conditions of the `episode_due` advisory hold and activation serves the `maps` packet
- **THEN** the packet carries `episode_due`
- **AND** nothing else in the packet differs from the same call without the advisory

#### Scenario: The call ledger does not report a map as zero pages
- **WHEN** activation serves the `maps` packet
- **THEN** the call ledger records the released-item count as unknown, not zero

### Requirement: The turn slice
A `maps` packet SHALL carry a `turn_slice` block beside the map, unless `EXOMEM_ACTIVATION_TURN_SLICE` is `off`. The slice is on by default and for any other value of the setting, and the setting has no effect in `anchors` mode.
- The slice SHALL list the leads that the guarded anchors compile selects for the user turn and the request's conversation: resolved and partial anchors, the senses of an ambiguous turn, pages that the turn names by title, related pages and the carried page. It SHALL NOT list `recent_context`. The anchors compile SHALL be one helper that both packet modes call. In `maps` mode it SHALL run with no continuity refs, no `anchor` and no attribution, SHALL read the conversation as "The turn slice follows the conversation" states, and SHALL NOT mint a token, learn or record heat. It MAY skip the material of the anchors that it resolved, which the slice never serves, and SHALL then give the same leads and state as the full compile.
- The block SHALL carry `state`, one of `ready`, `empty`, `skipped` or `unavailable`, a generation that serves only as the guard's record key, a fixed description, the items and, when some do not fit, an overflow count. The description, which only a `ready` block carries, SHALL say that the block holds what the turn and its conversation reached, with the evidence, and that it is not checked for relevance.
- Each item SHALL carry its catalogue entry's kind, title, description and description origin, its ref, the profile ref and the state line for anchors and collections, `match` and `evidence`. `match` SHALL be one of `resolved`, `partial`, `ambiguous`, `named`, `related` or `carried`. `evidence` SHALL be the categorical evidence kinds that the evidence requirement fixes, with no score.
- Display text SHALL come only from catalogue entries that the caller may see. A lead with no such entry SHALL be dropped. A turn with no admitted lead SHALL give `state: empty` and no item.
- The map SHALL compile first, over the caller's view, at the request's `max_chars` less a reserve that one named constant fixes, or with no reserve where that share cannot hold one line. A slice that fails or finds no room SHALL set its `state` and SHALL NOT remove or change the map. The slice SHALL use a cooperative deadline one activation stage reserve before the request deadline. The final disclosure guard SHALL still check the built map if a synchronous slice stage overruns that deadline. The slice SHALL NOT change `map_generation` or the `continuity` token. Slice lines SHALL be whole lines, lines that do not fit SHALL become the overflow count, and `used_chars` SHALL count the map and the slice together.
- For a restricted caller, the slice's lexical pass and its dependence check SHALL choose the turn's terms and rank on the pages that the caller admits.
- The terminal guard SHALL serve a slice item only from a record that the invocation pinned for the same caller and packet limit, and SHALL serve an `unavailable` slice otherwise. It SHALL drop a slice that stands beside no map.
- The relevant-due-refs association SHALL read the resolved items of the slice as it reads resolved anchors.
- The retrieve hook SHALL render the slice on a turn whose map generation is unchanged.

#### Scenario: An irrelevant turn gets no slice items
- **WHEN** the turn reaches no lead that the guard admits
- **THEN** `turn_slice.state` is `empty` and the block holds no item

#### Scenario: The slice does not change the map
- **WHEN** two turns, one that resolves an anchor and one that reaches nothing, activate over the same vault
- **THEN** both packets carry the same map block, the same `map_generation` and the same `continuity` token

#### Scenario: A withheld anchor changes no byte for a restricted caller
- **WHEN** a vault holds, beside a visible anchor, a withheld anchor of the same name and a withheld titled page
- **THEN** a restricted caller's packet is byte-identical to the packet from a vault without them

#### Scenario: Withheld pages move no lexical statistic of the slice
- **WHEN** a vault holds withheld pages that share words with the turn
- **THEN** a restricted caller's packet is byte-identical to the packet from a vault without them

#### Scenario: Due advice rides on a resolved lead
- **WHEN** the turn resolves an anchor and a due item bears on that anchor
- **THEN** the packet carries `relevant_due_refs` for it

#### Scenario: A failed slice keeps the map
- **WHEN** the slice cannot be built, or cannot be served
- **THEN** `turn_slice.state` is `unavailable` or `skipped`, and the map block is the one that any other turn gets

#### Scenario: A forged slice is not served
- **WHEN** a slice item was not pinned for this caller and packet limit, or the slice was built for a larger packet
- **THEN** the packet carries an `unavailable` slice and the map is unchanged

### Requirement: A context catalogue with bounded projections
The compiler SHALL maintain a context catalogue, distinct from the anchor catalogue. Its entry kinds SHALL be the closed set that its schema declares: topic, anchor, note, thread and collection.
- A note SHALL be a page that is not an anchor, a thread or a collection, and is outside the trees that the product's layout declaration names as raw material (Sources and Evidence), schema, governance or archive. Activation and the catalogue SHALL read that one declaration. A page whose lifecycle class is `retired` stays a note.
- A thread SHALL be the newest episode revision for one episode identity: the `ep-` key of the episode model together with the audience it was recorded under.
- A collection SHALL be a Records or Planning collection.
- Each entry SHALL carry:
  - a one-line description, or none, and the origin of that description;
  - its topic memberships;
  - its source refs;
  - the generation it was built from.

The context catalogue SHALL be a derived sidecar of its own: disposable, machine-local, rebuildable from the vault alone, and never read by recall. An entry's description SHALL be the first of these that exists, and its origin SHALL be the name in front of it:
1. `authored`: the page's `summary` field, or for a collection the `summary` field of its `_collection.md` page;
2. `registry`: for a topic, the `description` field of its domain's registry entry;
3. `model`: a model-made description of the page's current content, when a derived-description store exists;
4. `lede`: the page's structural lede, cut to one line;
5. `none`: the entry is shown as undescribed.

The server SHALL NOT call a model to make a description. When a derived-description store exists, it SHALL be a reserved internal-state path, so that no surface that lists, searches or reads vault files serves it directly. A derived description SHALL be visible only to callers who can see the page it describes.

The map SHALL be a projection of the catalogue that does not depend on the turn. It SHALL fit within the request's `max_chars` cap. Which entries the map lists SHALL be decided by registry-declared lifecycle classes and by entry activity, not by lists in code:
- An entry's lifecycle class SHALL be the status registry's `class` attribute of the entry's status.
- An entry's activity SHALL be its page's `updated` field or, for a thread, the date of its newest revision that the caller can see.
- The map SHALL order entries totally: by these rules, then by activity, newest first, then by ref. `exomem://map` SHALL page through the whole ordered projection, and activation SHALL return its first part within the budget.
- Entries whose lifecycle class is `superseded`, `retired` or `abandoned` SHALL appear only in domain maps. Each topic SHALL have a domain map: a projection of its entries, paginated at the read contract's page size. Entries with no topic SHALL be listed in an unfiled domain map. The map SHALL describe itself as an index of what exists, not as material relevant to the turn.

#### Scenario: The map does not depend on the turn
- **WHEN** two turns activate in `maps` mode with no catalogue change between them
- **THEN** both packets carry the same map

#### Scenario: Cold material stays reachable
- **WHEN** an entry does not fit the map
- **THEN** the domain map of each of its topics, or the unfiled domain map, lists it

### Requirement: Topic membership is declared
A topic SHALL be a domain that the vocabulary registry declares. An entry SHALL belong to a topic only through one of these:
- its page's `topics` field, a value or a list, names the domain;
- one of its page's project keys (its `project` and `projects` fields) maps to the domain through that key's hand-written `domain` field or a `project` carrier in the `topic-carriers` overlay registry; a project anchor belongs to its own key's domains;
- a `folder` carrier declares the domain and its folder contains the entry;
- a `tag` carrier declares the domain and matches one of the entry's frontmatter tags;
- a home declares the domain and its folder contains the entry;
- an authored relation from the entry to a page is of a relation kind whose registry family is `membership`, and that page declares the domain through its own topics, project keys, carriers or home.

A declared value SHALL resolve when the domains resolver returns it as a built-in, registered or alias key; a deprecated key SHALL resolve to its replacement. A value that does not resolve SHALL give no membership, and the catalogue SHALL count it as an unresolved declaration. A page's `domain` field SHALL NOT declare membership, because it names a source's subject or an experiment's folder. Membership SHALL run from the entry to the topic and SHALL NOT be transitive: an entry SHALL NOT join a topic that its relation's target reaches only through its own relations. A mention of an anchor SHALL NOT give the mentioning page that anchor's topics. Notes that are not anchors SHALL be catalogue entries in the topics they declare.

A caller denied the `topic-carriers` or `homes` overlay SHALL receive no membership from that overlay. A relation SHALL add membership only from a target admitted to the caller. Membership SHALL use the current registries at read time, so a carrier save changes the next map without a page write or catalogue refold.

#### Scenario: A vault-added domain gets a domain map
- **WHEN** the vault overlay adds a domain and pages declare it
- **THEN** the context catalogue holds a topic and a domain map for it without a code change

#### Scenario: A project key gives its pages a topic
- **WHEN** the project-key registry maps a key to a domain and a note names that key in its `project` field
- **THEN** the note is an entry of that domain's topic

#### Scenario: An unresolved topic is counted, not guessed
- **WHEN** a page edited outside Exomem names a value in its `topics` field that the domains registry does not hold
- **THEN** the page joins no topic through that value and the catalogue counts one unresolved declaration

#### Scenario: An experiment's folder domain is not a topic
- **WHEN** an experiment page carries `domain: ops` and no `topics` field
- **THEN** it joins no topic through its `domain` field

#### Scenario: A mention does not spread membership
- **WHEN** a note mentions an anchor of another topic and has no relation of the membership family to it
- **THEN** the note does not join that topic

#### Scenario: A project carrier gives its pages a topic
- **WHEN** a project carrier declares a topic and a note names its key in `project` or `projects`
- **THEN** the note joins that topic without a change to the project-key file

#### Scenario: A folder carrier gives contained entries a topic
- **WHEN** a folder carrier declares a topic and its folder contains a catalogue entry
- **THEN** the entry joins that topic

#### Scenario: A tag carrier files a note in a type folder
- **WHEN** a note in a type folder has a tag whose carrier declares a topic
- **THEN** the note joins that topic without a page write

#### Scenario: A home gives membership
- **WHEN** a home declares a topic and its folder contains a catalogue entry
- **THEN** the entry joins that topic

#### Scenario: A denied overlay gives no membership
- **WHEN** a caller may not read the carrier or home overlay that declares a topic
- **THEN** that overlay gives no topic membership to the caller's entries

#### Scenario: A membership target declares topics through a carrier
- **WHEN** an admitted membership-relation target declares a topic through a carrier
- **THEN** the source entry joins that topic without following the target's relations

### Requirement: Profiles read by ref
A caller SHALL be able to read an anchor profile and a topic profile by ref. A profile SHALL be compiled through the role lanes over the anchor or over the topic's members, with the categories and roles that the registries declare. Each profile line SHALL be one of these:
- a semantic unit with its category, role, currency and ref;
- a current-state line from the current-state authority, with its as-of date and the source of that date;
- a ref to a page or a unit.

A unit that does not fit SHALL become a ref and SHALL NOT be cut. A unit's as-of date SHALL be its own authored date. A page's modification date SHALL NOT stand in for a unit's date.

#### Scenario: A superseded unit is marked
- **WHEN** a profile unit has a current successor visible to the caller
- **THEN** the profile shows the successor, or marks the unit superseded and names its successor

#### Scenario: A unit without a date stays undated
- **WHEN** a unit has no authored date
- **THEN** its profile line carries no as-of date

### Requirement: Derived views resolve through one read contract
`read_memory` SHALL resolve these refs on every surface that serves `read_memory`:
- `exomem://map`, the map;
- `exomem://map/topic/<domain key>` and `exomem://map/unfiled`, the domain maps;
- `exomem://profile/topic/<domain key>` and `exomem://profile/anchor/<percent-encoded anchor ref>`, the profiles.

Each response SHALL carry the ref, the view's generation, a stale flag and at most 40 items. Further items SHALL be reachable by an opaque continuation token that is bound to the view, the caller's view and the generation. A malformed, unknown, expired or differently bound token SHALL return the existing `INVALID_CONTINUATION` refusal. A token bound to the same view and caller but an older generation SHALL return `CONTINUATION_STALE`, and the caller restarts from the first page. A ref that names no view visible to the caller SHALL return `NOT_FOUND`. A view SHALL be built from the indexes as they are published. When an input that the caller can see changed and the indexes have not yet published that change, the response SHALL serve the view built from the published indexes, marked stale. A cached build SHALL be served only while its inputs are unchanged, or marked stale; a caller whose builds are not cached SHALL get a build per request. A view is stale only when an input that the caller can see changed. When the catalogue cannot yet tell whether a pending change touches an input that a restricted caller can see, it SHALL answer that caller with the warming state, not with a stale mark. A view's generation SHALL be a digest of what the caller can see, so two generations compare only as equal or different. Titles, descriptions, current-state statements and every profile line SHALL be served without wikilinks, and the terminal guard SHALL serve each item's title and description from the catalogue entry that the caller may see, so that display text never depends on a page the caller cannot see. Each item SHALL carry the display text that its generation was compiled from: the terminal guard rechecks authorization against the current state, and it SHALL drop an item rather than serve newer text under an unchanged generation. Topic membership, topic items and the domain registry's labels and descriptions SHALL be served only to a caller whom that registry's admission contract admits. For any other caller, a topic ref SHALL return `NOT_FOUND` with no warming state, and no item SHALL be filed under a topic.

#### Scenario: A stale profile is marked
- **WHEN** a member of a profile changed and the indexes the profile reads have not yet published that change
- **THEN** reading the profile returns the build from the published indexes, marked stale, for the owner and for a restricted caller alike

### Requirement: Descriptions and projections stay current on write
A write tool that creates or changes a context-catalogue entry SHALL accept a one-line description and a `topics` value from the writing agent, and store them in the page's `summary` and `topics` fields. A description that the agent did not supply SHALL be derived and marked as derived. A stored derived description SHALL NOT be stored under Sources or Evidence. A write that sets a page's `topics` field SHALL resolve each value through the domains resolver that source capture uses, and SHALL register a new value as capture does, with a warning on a near-miss. When registration refuses a value, as capture does on an invalid key or a path collision, the write SHALL refuse with the same error. A write SHALL invalidate every projection and profile whose inputs it changed, including old and new memberships and incoming relations. Publishing a projection SHALL mean replacing the current one. A build from a catalogue state older than the current one SHALL NOT be published.

#### Scenario: A capture reaches the profile it touches
- **WHEN** an agent records a new decision about an anchor and derived sync reports the profile refresh complete
- **THEN** the anchor's profile carries the decision with its own date

#### Scenario: A rename moves the entry
- **WHEN** a page is renamed and derived sync reports the refresh complete
- **THEN** the context catalogue, the map and every domain map that listed it carry the new ref and no line for the old one

### Requirement: Projections are computed over the caller's view
The context catalogue, map, domain maps and profiles served to a caller SHALL be computed over that caller's view. A hidden entry SHALL NOT affect anything served from them:
- any description;
- selection, ranking or ordering;
- caps or counts;
- staleness marks;
- generation tokens.

The egress guard SHALL cover every new packet block and field.

#### Scenario: A withheld entry changes nothing a non-owner sees
- **WHEN** a withheld entry is added to a topic that a non-owner can see
- **THEN** that caller's map, domain map and topic profile are unchanged, including their order and counts

### Requirement: The default packet mode follows an operator ruling
The default packet mode SHALL be `maps` by operator ruling, not by the result of an evaluation. A paired evaluation SHALL keep measuring first answers and finding gaps in `maps` mode, and it SHALL NOT gate the default. Its held-out split SHALL stay sealed and unread until one later measure, which is not a switch gate. These parts of the evaluation SHALL be fixed before any held-out generation:
- the cases, their groups and the arms, with each arm's server mode, tools and instructions;
- the agent and its pull budget;
- the scoring rule and the judge's verdict schema;
- the retry and failure policy;
- the tolerances and the decision rule.

The arms SHALL include a pull-instructions arm with no map. The cases SHALL include ordinary turns sampled without regard to any arm's outcome, beside the cases of known misses. The primary measure SHALL be whether the answer to each case's scored turn uses the required current facts and constraints and asserts no forbidden claim as current. The report SHALL state whether each of these holds:
- on held-out cases that expect memory, miss cases and ordinary turns pooled, `maps` is superior to `anchors` on the primary measure, with each stratum also reported;
- on held-out ordinary turns, `maps` is non-inferior to `anchors` within the fixed tolerance;
- `maps` is superior to the pull-instructions arm, or non-inferior to it within the fixed tolerance and superior on memory calls per case;
- contamination on cases without relevant memory is non-inferior within the fixed tolerance;
- `maps` loses no activation-audit positive case that `anchors` passes.

#### Scenario: The evaluation does not gate the default
- **WHEN** the held-out evaluation has not run, or has run and not met every comparison
- **THEN** activation still serves the `maps` packet by default

### Requirement: Activation carries the live capture policy
When the request carries no continuity token, or its token names no capture-policy digest or a digest that differs from the current one, `activate_context` SHALL attach one `capture_policy` block. The block SHALL state the effective `proactive_capture` disposition in plain words and, unless that disposition is `off`, the vault's effective `link_acceptance` disposition, the durable-capture classes with their routing and quiet negatives, the check of the relation queue before an affiliation facet, the correction rule (stored advice the user says failed, or a claim the user corrects, is durable and is corrected under `proactive_capture`), the hand-over rule under `proactive_capture` (keep the exact bytes of every generated file handed to the user), and the route for a reported delivery (search for the artifact's Evidence receipt, then append one delivery Record that links it). Unless the disposition is `off`, the block SHALL carry the full capture rule under the key `rules`, and its `say` text SHALL carry a one-sentence form of that rule, because a hook installed before `rules` existed renders `say` alone. The server SHALL build the block from the constants that bootstrap serves, attach it outside the packet cache, reserve its characters inside `limit_chars` from the map's room and not from the turn slice's share, and compute it independently of the turn's content and free of vault content. The `rules` text SHALL have its own bound and SHALL NOT take map room: the server SHALL NOT reserve it, SHALL NOT count it in `budget.used_chars`, and SHALL NOT use it to decide whether the block fits. `budget.serialized_chars` SHALL still count it, because that field names what is sent. The server SHALL name the current digest in the continuity token that the response returns when the caller then holds the current policy, because the response carries the whole block or the request's token already named the digest, and SHALL keep no delivery state of its own. The default connector reply is fitted to `max_chars` after the packet, and there an owed block MAY take a shorter form, down to one sentence each for the dispositions that it states; a shorter form SHALL NOT count as the block. A token that is not valid or a digest field that is absent SHALL read as no digest. The `say` text SHALL NOT exceed 1,600 characters rendered, header included, at every disposition and link-acceptance value. The `rules` text SHALL NOT exceed 1,000 characters.

#### Scenario: The block agrees with the bootstrap envelope
- **WHEN** the effective disposition is `off`, `advisory` or `silent`, set by prominence, by an envelope override or by the unreadable-preference floor
- **THEN** the block's `disposition` equals the disposition that bootstrap serves for `proactive_capture` in the same scope

#### Scenario: The block's link disposition equals bootstrap's
- **WHEN** the effective `link_acceptance` is `off`, `advisory` or `confirm-shortcut`, set by derivation from the level or by an envelope override
- **THEN** the block's `link_acceptance` equals the disposition that bootstrap serves for `link_acceptance` in the same scope
- **AND** the block's text states that value, not the derived one

#### Scenario: A link_acceptance change re-arms the block
- **WHEN** a caller holds the block and then the vault's `link_acceptance` changes
- **THEN** the next activation packet carries a block with the new value, even when the request carries the continuity token

#### Scenario: The block is sent once and re-armed
- **WHEN** a caller has received the block and next sends the continuity token that the response returned
- **THEN** the packet carries no block
- **AND** a request without a continuity token carries the block again

#### Scenario: The block is sent once over the stateless transport
- **WHEN** a client calls `recall_context` through the stateless HTTP transport, where every request is a fresh session, and echoes the returned continuity token on each call, and the first reply has room for the whole block
- **THEN** only the first reply carries the block

#### Scenario: A policy change reaches the next turn
- **WHEN** a caller saves a new preference after receiving the block
- **THEN** the next activation packet carries a block with the new disposition, even when the request carries the continuity token

#### Scenario: A full map still delivers the block
- **WHEN** the map fills the character budget and the block is owed
- **THEN** the packet carries the block and `used_chars` does not exceed `limit_chars`

#### Scenario: The block does not shrink the turn slice
- **WHEN** a request is owed the block and the turn reaches more leads than fit the slice's share of a budget that has no block
- **THEN** the packet serves the same leads as the same request that holds the policy
- **AND** the map's index is the part that holds fewer items

#### Scenario: A request too small for the block leaves it owed
- **WHEN** a request's budget would leave the map under the smallest budget that a request may ask for
- **THEN** the packet carries no block and the returned token names no digest
- **AND** the default connector reply carries a shorter form of it
- **AND** the next request that echoes that token and has the room carries the block

#### Scenario: A packet with no token carries the block every time
- **WHEN** the packet carries no continuity token, as an abstention under `EXOMEM_DISABLE_WORKING_SET` does
- **THEN** the packet carries the block, and so does every later packet that carries no token

#### Scenario: The quiet disposition carries no doctrine
- **WHEN** the effective disposition is `off`
- **THEN** the block states that writes need an explicit request and carries no capture classes, no `rules` and no `link_acceptance` value

#### Scenario: A client with no hook receives the full rule
- **WHEN** a client that has no hook calls `recall_context` at any disposition except `off`, and the reply has room for the whole block
- **THEN** the reply's block carries the full capture rule under `rules`
- **AND** the block's `say` text carries the one-sentence form of the rule

#### Scenario: The full rule takes no map room
- **WHEN** a request carries no continuity token and the block is attached with `rules`
- **THEN** the map is the same whatever the length of the `rules` text
- **AND** `budget.used_chars` does not count `rules`, and `budget.serialized_chars` does
- **AND** the smallest `max_chars` that receives the block is the same as it was without `rules`

#### Scenario: A hook that renders `say` alone still shows the rule
- **WHEN** a hook installed before the `rules` key existed renders the block at any disposition and link-acceptance value except `off`
- **THEN** its rendering is within 1,600 characters and contains the one-sentence form of the rule, not the lead sentence alone

#### Scenario: The block carries the correction rule
- **WHEN** the effective disposition is `advisory` or `silent`
- **THEN** the block states that stored advice the user says failed, or a claim the user corrects, is corrected under `proactive_capture`
- **AND** the sentence is the one that the `balanced` and `maximal` contracts serve

### Requirement: Method items carry the approval verdict

An item of `task_context.methods` SHALL carry an `approval` field only when the caller's verdict is `approved` or `stale`, and an item without the field SHALL read `unapproved`. The value SHALL come from the verdict function of the `procedure-approval` capability, for the caller's view. A caller that is not the vault owner SHALL receive `approved` or no field. An `approved` item's prose line, 'Approved procedure: "<title>". Read it, then follow it where it fits.', SHALL replace its method line, and the shared prose counter SHALL charge it in place of that line. The title SHALL come from the approved bytes: the frontmatter title, else the first H1, else the page's ref, and never the file name. An `approved` item's `read_ref` SHALL be the page's stable ref, never its path. Every method line SHALL quote and escape its title, so that no title reads as part of the fixed instruction. The line SHALL carry no step and no page text other than that title. An item that does not fit with its line SHALL follow the existing overflow rules. Approval SHALL NOT change which methods the packet selects or their order. A `method_versions` entry of the continuity token SHALL carry the item's `approval` only when the item carries it, and an entry without the field SHALL read as `unapproved`. Revalidation SHALL compare each carried entry's `approval` with the caller's current verdict. When they differ, revalidation SHALL reset the held methods with the existing generic reset, even when the page bytes are unchanged. When the approvals ledger cannot be read for a method's ref, the item SHALL read `unapproved` and the packet SHALL report the task-context lane as failed.

#### Scenario: An approved method carries one line
- **WHEN** the owner approved a release procedure and a client activates a matching software task
- **THEN** the method item carries `approval` set to `approved`
- **AND** the item's line names the quoted title and says to read the page and follow it where it fits, in place of the method line
- **AND** the packet carries none of the page's steps

#### Scenario: A revoke with unchanged bytes resets the next activation
- **WHEN** a client holds an approved method and the owner then revokes it, with the page bytes unchanged
- **THEN** the client's next activation that carries its continuity token resets the held methods
- **AND** the method item, if still relevant, carries no `approval` field, and neither does its entry in the new token

#### Scenario: Approval does not rank
- **WHEN** two methods match a task equally and the owner has approved only one of them
- **THEN** the packet selects and orders them as it does when neither is approved

#### Scenario: An older token carries no approval field
- **WHEN** an activation receives a valid token whose method entries have no `approval`
- **THEN** each entry reads as `unapproved`
- **AND** a held method that is now `approved` resets, and a held method that is still `unapproved` does not

#### Scenario: A crowded packet charges the line
- **WHEN** the approved line and the other task lines together exceed the shared budget
- **THEN** the packet applies the existing overflow rules and `used_chars` does not exceed `limit_chars`

#### Scenario: A renamed approved page keeps its own title
- **WHEN** an approved page with no frontmatter title and no H1 moves to a new file name with unchanged bytes
- **THEN** the method item still reads `approved`
- **AND** its line names the page's ref and never the new file name
- **AND** its `read_ref` is the page's ref, which `read_memory` opens

#### Scenario: An unreadable ledger marks the packet incomplete
- **WHEN** the approval key or the approvals ledger cannot be read while a client activates a task with an approved method
- **THEN** the method item carries no `approval` field
- **AND** the packet reports the task-context lane as failed

### Requirement: Served connections carry a reason
Activation SHALL read a page's connections through one batched read of the graph owner's
neighbour API in both directions, under the caller's view, and SHALL serve each connection with
its relation key, its direction relative to the page, the target's canonical ref and title, and a
`why`. The `why` SHALL state the relation and direction. When the caller has unrestricted
source access, it SHALL quote the prose that accompanies the link in the authoring
sentence or bullet when egress permits that quote. Otherwise it SHALL use the target's
opening clause when egress permits it. If neither supplies releasable prose, the relation
and direction stand alone. Callers whose source reads require a release projection receive
the relation and direction as the `why`. Each quote SHALL pass the egress rules that govern
unit text. A quote SHALL show a wikilink by its display name only when the
link resolves to a page the caller can see. If any link fails that check, the quote is
unavailable. The `why` SHALL contain no wikilink and SHALL NOT exceed 140 characters.
Connections SHALL be ranked only by closed relation attributes, in this order: a relation
carrying `replaces`, `corrects`, `opposes` or `settles`;
then one carrying `sources`; then any other relation that is neither `generic` nor `associative`;
then generic and associative relations. An inbound connection whose relation carries `replaces`
SHALL rank first. Within a tier, a target whose planning status class is `open` SHALL rank first,
and the owner API's order SHALL stand otherwise. A target the caller may not see SHALL never be
named, and no relation key or family name SHALL decide the order. When the graph cannot answer,
pages SHALL be served without connections and the packet SHALL report the gap with the existing
missing reasons.

#### Scenario: A replaced page names its replacement first
- **WHEN** a served page is the target of a `supersedes` edge from a newer page and also links
  three other pages with `links_to`
- **AND** the newer page links to the replaced page in prose the caller can quote
- **THEN** its first connection is the inbound `supersedes` edge to the newer page
- **AND** its `why` names the relation, the inbound direction and the newer page's sentence that
  carries the link

#### Scenario: A note leads to the source it was compiled from
- **WHEN** a served note authors `derived_from` to a source page and plain links to two notes
- **THEN** the `derived_from` connection ranks before both plain links

#### Scenario: A withheld page is never a connection
- **WHEN** a restricted caller's served page links a page withheld from that caller
- **THEN** no connection names the withheld page and no `why` quotes text that names it

#### Scenario: Graph unavailable
- **WHEN** the graph cannot answer during activation
- **THEN** leads and anchors are served without connections and the packet reports the gap

### Requirement: A lead keeps its first connection
Task discovery SHALL admit each lead together with its first ranked connection when both fit the
allowance. When only the lead fits, it SHALL be served without connections and the candidate
SHALL count the connections it omits. A lead's own methods SHALL outrank its first connection: when
a method does not fit beside the connection, the connection waits and returns only if room remains.
A first connection MAY take the room of a later lead. Further connections SHALL fill the room that
remains after every lead and method, in lead order. The connection line SHALL tell the agent to read a
connection when its reason bears on the answer. The served-context record SHALL keep each offered
connection's relation, target ref and tier, with no title or `why`.

#### Scenario: A lead and its first connection are admitted together
- **WHEN** the allowance holds four leads with one connection each, or six leads without
  connections
- **THEN** four leads are served, each with its first connection, and the remaining leads are
  reported as cut for budget

#### Scenario: A lead's method outranks its first connection
- **WHEN** the allowance holds a lead with either its method or its first connection, not both
- **THEN** the lead is served with its method, and the connection is served only if room remains

#### Scenario: The record names what was offered
- **WHEN** a packet serves a lead with two connections
- **THEN** the served-context record lists both connections' relation, target ref and tier

### Requirement: Resolved anchors serve their connections
For each resolved anchor, activation SHALL serve up to four of the anchor page's ranked
connections as `pointers[]` entries (ref, title, why) through the `graph` lane. The anchor's
neighbourhood for the other lanes SHALL be traversed under the `recall` traversal profile at
depth at most 2, within the existing node and edge bounds, and under the reader's release decision:
a page the reader cannot see is never a hop, so a restricted packet is identical whether or not
that page exists. A connection pointer's reason is `requires_read`.

#### Scenario: An anchor names its typed connections
- **WHEN** a turn resolves an entity anchor that one note `refines` and that links its owner's
  page with `about_entity`
- **THEN** the packet's `pointers[]` lists both, each with a `why`, and the `refines` connection
  ranks first

#### Scenario: A plainly linked note reaches the unit lanes
- **WHEN** a resolved anchor links a note only through `links_to`
- **THEN** that note is inside the anchor neighbourhood the unit lanes read

### Requirement: A directly named note leads incidental task matches

With full source access, the default task projection SHALL prefer a current compiled note when the turn reaches its released title by the existing title evidence rule. Routed collections SHALL retain precedence. Prior order SHALL hold within each group. The released-corpus lane SHALL retain its order. An enabled context-fit interpreter MAY reorder the result.

#### Scenario: A named note and a peripheral share a request

- **WHEN** a compound turn names a current admitted compiled note and another subject
- **AND** an incidental candidate would rank above the note by discovery score
- **THEN** the default task block puts the named note ahead of the incidental match

#### Scenario: Only incidental text matches

- **WHEN** the turn names no current admitted compiled note by title
- **THEN** task discovery retains its existing order

### Requirement: Readable Cross-Page Unit Replacements Retire Current Context

For callers with unrestricted source access, stance, domain profiles and recorded positions SHALL omit a unit that a valid successor on a live or historical governed authoring page names through an exact cross-page relation with replacing behaviour. The original unit SHALL remain readable through its existing reference. If the lookup for admitted claims is incomplete, the affected projection SHALL be unavailable. Shared projections SHALL remain independent of these cross-page edges.

#### Scenario: The replacement comes from outside the current-context set

- **WHEN** a later inspection replaces one unit in the standing equipment summary through an exact typed link
- **THEN** activation omits that unit from the current lines
- **AND** another unit beside the predecessor remains current
- **AND** the original unit remains readable at its reference

#### Scenario: A newer unlinked claim is available

- **WHEN** a newer inspection supplies similar text without an exact replacement relation
- **THEN** the newer inspection alone does not retire the older unit

#### Scenario: The successor is withheld

- **WHEN** a caller can read the predecessor but cannot read the cross-page successor
- **THEN** the predecessor's current-context state, counts and public metadata agree with the state in which the successor is absent

### Requirement: Recall serves prior-attempt pointers for recurring groups

The recall packet SHALL carry a `recurrence` block of at most two pointers from the `recurring_outcomes` projection for the caller's view. A group SHALL qualify when its group page or its bound collection's manifest is served in the same packet as an anchor, a task-context lead or a method. The block SHALL be absent when no group qualifies.

#### Scenario: A served diagnosis carries its history

- **WHEN** task context serves a diagnosis page that is the group page of a recurring group
- **THEN** the packet carries a pointer for that group

#### Scenario: A served collection carries its recurring groups

- **WHEN** task context serves the manifest of a bound incident collection and no group page, and one group of that collection has four open rows
- **THEN** the packet carries a pointer for that group

#### Scenario: Nothing qualifies

- **WHEN** no recurring group page or bound collection is served and no served page or resolved anchor has a matching project
- **THEN** the packet carries no `recurrence` block

### Requirement: A prior-attempt pointer is small and changes no ranking

Qualifying groups SHALL be ordered by open count, then latest date, then group identity. Each pointer SHALL carry the group title and reference, the open count with its first and last dates, `regressed` where it applies, the two latest open row references, and no unit text. The block SHALL count against the packet budget, SHALL become overflow references when the budget is spent, and SHALL NOT change any other lane.

#### Scenario: The budget is spent

- **WHEN** the packet's prose budget is exhausted before the block
- **THEN** each qualifying pointer appears as an overflow reference and no other lane loses an item to it

### Requirement: The project rule follows project admission

For a caller admitted to the project registry, a group SHALL also qualify when a served page or resolved anchor has a project that the bound collection's `claims.match.project` declares. A caller that may not read the project registry SHALL qualify groups by the served page and collection rule only. The project of a served page or anchor SHALL NOT qualify a group for that caller.

#### Scenario: A restricted caller gets no project-derived pointer

- **WHEN** a caller without project admission is served a page whose project matches a bound collection, and no recurring group page is served
- **THEN** the packet carries no `recurrence` block

#### Scenario: Work on a product meets its recurring failures

- **WHEN** a turn does not name the product, task context serves a page whose `projects` names `example`, and a bound incident collection declares `claims.match.project: [example]` with a group of twelve open rows
- **THEN** the packet carries a `recurrence` pointer for that group with open count twelve and its two latest open rows

### Requirement: Task leads follow the fused ranking of the discovery lanes

Task discovery SHALL order its leads by the reciprocal-rank fusion of its lanes' rankings for the turn and the focus, at search's adopted fusion constant, with the keyword and dense readings at search's per-lane depth and the method search at the lead limit. After fusion, a routed collection SHALL come first and a compiled note SHALL precede a Source it compiled. A restricted caller's released-corpus lane SHALL keep its own order.

#### Scenario: A busier subject that shares a word does not fill every lead

- **WHEN** more pages than the lead limit repeat one of the turn's words in another sense, and the agent gives no focus
- **AND** the page the turn is about is the dense reading's first page, and the keyword reading ranks it within its candidate depth
- **THEN** the fused ranking places that page ahead of every page that only the keyword reading ranks

#### Scenario: One reading alone keeps its order

- **WHEN** only the keyword reading lists pages for the turn: the dense reading and the method search list none, and the agent gives no focus
- **THEN** the fused ranking follows the keyword reading's order

### Requirement: A named page's ledger rides the packet

A served `recall_context` packet SHALL carry a top-level `subject_records` block, outside `task_context`, when a ledger applies and the block holds an entry or its own state; otherwise it SHALL carry no such key. A ledger applies when a lead's evidence holds `exact_alias` and a readable collection declares `subject` and holds a turn term in its effective `claims`. An entry pairs that lead with a ledger citing it through `subject.field`. The block SHALL NOT change method items or `next_action`.

#### Scenario: A named person's ledger is served

- **WHEN** a ledger declares `subject`, its rows cite two people, and the turn names one of them and a claim term of the ledger
- **THEN** `subject_records` holds one `ready` entry for that person, and the other person's rows count nowhere in it

#### Scenario: A turn that does not touch the ledger gets no block

- **WHEN** the turn names the person but holds no claim term of the ledger
- **THEN** the packet carries no `subject_records` key

#### Scenario: A page no row cites gets no block

- **WHEN** the turn holds the ledger's claim term and names a page that no row of the ledger cites
- **THEN** the packet carries no `subject_records` key

#### Scenario: A lead the turn does not name gets no block

- **WHEN** a lead's evidence does not hold `exact_alias`
- **THEN** no entry is built for that lead

#### Scenario: A starved task context keeps the ledger

- **WHEN** the request's deadline runs out after the turn slice resolves its leads and before the task context is built
- **THEN** the packet still carries the `ready` entry

### Requirement: A ready entry reports its sums and unknowns honestly

A `ready` entry SHALL lead with `summary`, a sentence built at render time from its own values. It SHALL carry `anchor`, `collection`, `measure`, `state`, `by_state` when `state` is declared, `total`, `unknown`, up to `recent` `newest` rows, and the `capture.method` page when it resolves for the caller. A row with no measure SHALL count in `rows` and `unknown.measure`, never in a sum. A sum SHALL keep its values' most decimal places, and with no known measure SHALL be null.

#### Scenario: An unknown amount is not a zero

- **WHEN** one cited row has no amount and another has no date
- **THEN** the entry counts both rows, reports `unknown.measure` 1 and `unknown.order` 1, and the missing amount adds nothing to any sum

#### Scenario: Decimal amounts sum without float noise

- **WHEN** a person's settled rows hold 0.1, 0.2 and -4.15
- **THEN** the settled sum is -3.85 in `by_state` and in `summary`

#### Scenario: Amounts that cancel sum to zero, not minus zero

- **WHEN** a person's settled rows hold -0.1, -0.2 and 0.3
- **THEN** the settled sum is 0.0 in `by_state` and in `summary`, never -0.0

#### Scenario: The summary repeats the values

- **WHEN** a `ready` entry is served
- **THEN** its first key is `summary`, and the sentence names the anchor, each state's sum, the unknown counts and the newest date

### Requirement: The hook shows every ledger entry

The Claude Code hook SHALL render the `subject_records` block in every layout that it renders a resolved packet in: the block's state and reason, and one line per entry with its `summary` and `measure.description`, or its page, collection and `reason`. Lines that its ceiling cuts, and pairs without an entry, SHALL be counted on a last line. When no whole line fits, one line SHALL count the entries.

#### Scenario: A hook-served turn sees the tally and what its sign means

- **WHEN** a hook-delivered packet carries a `ready` entry and an `omitted` stub
- **THEN** the injected block holds the entry's `summary` with its `measure.description`, and the stub's `reason`, each with the collection's ref

#### Scenario: A ceiling too small for any tally line

- **WHEN** the hook's ceiling holds no whole tally line
- **THEN** the injected block still holds one line that counts the entries

### Requirement: A measure's description is bounded

A `ready` entry's `measure.description` SHALL be the measure field's `description`, cut to 200 characters and ending in `…` when longer, so a long description cannot crowd an entry's sums out of the packet.

#### Scenario: A long description is cut

- **WHEN** the measure field's `description` runs to thousands of characters
- **THEN** the entry stays `ready` with its sums, and its `measure.description` holds at most 200 characters ending in `…`

### Requirement: A total is arithmetic, not a balance

`total.sum` SHALL be the arithmetic sum of the measure over every state, and `summary` SHALL NOT call it a balance. Which states count toward what is owed is for the collection's method page to say.

#### Scenario: A provisional row counts in the total

- **WHEN** a person's rows hold 55 settled and 25 provisional
- **THEN** `total.sum` is 80, and `by_state` shows the two states apart

### Requirement: An entry without numbers says why

A `warming`, `unavailable` or `omitted` entry SHALL lead with `reason`, a sentence that the agent can repeat, and SHALL carry `anchor`, `collection` and `state`. It SHALL carry no `measure`, no sum and no count. A link index still building for `subject.field` SHALL make the entry `warming`.

#### Scenario: A building index says so

- **WHEN** the ledger's link index for `subject.field` is still building
- **THEN** the entry is `warming` with a reason and carries no sum and no `measure`

### Requirement: A ledger entry admits rows as lead citations do

The block SHALL use the admission of the packet's lead citations. Before it says anything of a pair, the server SHALL prove that the caller may read a row that cites the lead through `subject.field`. A pair without that proof SHALL get no entry of any state. Only then SHALL a field the sums need that the caller may not read make the entry `unavailable`. A row that the caller may not read SHALL be absent from every sum and count.

#### Scenario: A withheld row leaves no trace

- **WHEN** a purpose-narrowed rule withholds one cited row from the caller
- **THEN** the entry's sums and counts are those of the rows that the caller may read, and the entry stays `ready`

#### Scenario: A withheld amount field gives no total

- **WHEN** the caller may read the ledger's rows but not its amount field
- **THEN** the entry is `unavailable` with a reason and carries no sum

#### Scenario: A withheld amount and withheld rows say nothing

- **WHEN** the caller may read neither the amount field nor any row that cites the person
- **THEN** the packet carries no `subject_records` key and does not name the ledger

### Requirement: Nothing a turn names is dropped in silence

The block SHALL hold `entries` and `omitted`, and SHALL count in `budget.used_chars` before the leads' `cited_by` lists. At most three entries SHALL carry numbers; each later pair SHALL be an `omitted` stub. An entry that does not fit SHALL drop `newest`, then become an `omitted` stub. `omitted` SHALL count the pairs that the cap or budget left without an entry, stubbed or not. A lead whose `ready` entry has `newest` SHALL fill `cited_by` from fields other than that ledger's `subject.field`.

#### Scenario: A small packet keeps the sums

- **WHEN** the full entry does not fit the packet's remaining characters but the entry without `newest` does
- **THEN** the packet carries the entry without `newest`, and `budget.used_chars` counts it

#### Scenario: A nearly full packet names what it left out

- **WHEN** only a stub fits the packet's remaining characters
- **THEN** `entries` holds an `omitted` stub for the pair, `omitted` is 1, and the stub carries no number

#### Scenario: A fourth person is named as left out

- **WHEN** a turn's leads are cited by four people's rows of one ledger
- **THEN** the first three entries carry their numbers and the fourth is an `omitted` stub

#### Scenario: The newest rows stand for their ledger's citations alone

- **WHEN** a lead's `ready` entry carries `newest`, a row of another collection also cites the lead, and the ledger's collection id sorts before or after the other's
- **THEN** the lead keeps `cited_by_count`, and its `cited_by` holds the other collection's citation and none of the ledger's

#### Scenario: An entry without newest rows leaves the citations whole

- **WHEN** the ledger declares `recent` 0, so its `ready` entry carries no `newest`
- **THEN** the lead's `cited_by` keeps the ledger's citations

### Requirement: A ledger whose claim is in the turn holds back its room

When a readable `subject` collection holds a claim of the turn, the activation SHALL hold back a quarter of the packet's room, at least 1,000 characters, before it composes the other lanes, unless the rest would fall below the smallest budget. The composed lanes SHALL give up that room; room the block does not use SHALL stay open to the carriers charged after it. The block SHALL be charged before carriers that hold back no room.

#### Scenario: Lanes that spend all their room leave the sums their room

- **WHEN** a ledger with two states and short titles holds a claim of the turn, the turn names a person its rows cite, the other lanes spend every character they are given, and the packet's room exceeds 1,000 characters plus the smallest budget
- **THEN** the packet carries that person's entry with its sums, at least without `newest`

#### Scenario: A turn that touches no ledger keeps its whole room

- **WHEN** no readable collection that declares `subject` holds a claim of the turn
- **THEN** the activation holds back no room for the block

### Requirement: A block that cannot be read says so

Once a ledger applies, the block SHALL say what it could not read. A read session spent or cancelled in an admission or a proof and a page index that cannot be read SHALL each make the block `unavailable`, led by a `reason`, with no entries and `omitted` 0. A ledger whose `subject.field` index is still building SHALL make the block `warming`, beside the entries other ledgers prove. Neither state SHALL name a page, and whether a ledger applies SHALL NOT depend on the page asked about.

#### Scenario: A deadline spent proving a pair makes the block unavailable

- **WHEN** the read session's deadline passes during a pair's proof
- **THEN** `subject_records` leads with a `reason`, is `unavailable`, holds no entries and has `omitted` 0

#### Scenario: A deadline spent admitting a ledger makes the block unavailable

- **WHEN** one ledger applies and the read session's deadline passes while a second ledger is admitted
- **THEN** `subject_records` is `unavailable` and holds no entries, so the second ledger is not left out in silence

#### Scenario: A page index that cannot be read reads alike for every page

- **WHEN** the page index cannot be read, and the turn names a page that the ledger's rows cite or one that no row cites
- **THEN** both packets carry the same `unavailable` block, which names neither page

#### Scenario: A freshly declared ledger says warming

- **WHEN** a ledger is declared and its index of `subject.field` is not built yet
- **THEN** `subject_records` leads with a `reason`, is `warming`, holds no entries and names neither the page nor the ledger

#### Scenario: A turn no ledger applies to hears nothing of a failure

- **WHEN** the page index cannot be read, and the turn holds no claim term of any ledger
- **THEN** the packet carries no `subject_records` key

### Requirement: A collection that refuses its own admission costs the other ledgers nothing

A collection whose own admission fails while the read session is live, such as one whose layout is being converted, SHALL add no entry and SHALL NOT give the block a state. The ledgers admitted beside it SHALL be served as if it were absent, whichever collection's id sorts first.

#### Scenario: A collection mid-conversion leaves the ledger served

- **WHEN** a collection that declares `subject` has no published layout, and its id sorts before or after the ledger's
- **THEN** the ledger's entry is `ready` with its sums, and the block carries no state of its own

### Requirement: A pair whose sums cannot be read says so in its entry

A failure inside a proven pair's grouped aggregate, total or newest read SHALL make that pair's entry `unavailable`, led by a `reason` and carrying no number. The failure SHALL NOT by itself give the block a state, because the pair was already proven readable.

#### Scenario: A sum past the integer range makes its entry unavailable

- **WHEN** the integer sum of a person's rows exceeds the signed 64-bit range, within one state or across states
- **THEN** the entry is `unavailable` with a reason and no total, and the block carries no state of its own

### Requirement: A ledger block is bounded in statements and time

Each pair SHALL use one bounded proof. A released join permits one grouped sum and at most one newest-row read bounded by `recent`. Neither read runs a statement per row. The tally SHALL use the Records digest's shared snapshot and deadline when present, or a standalone Records session. The two-state benchmark SHALL meet p95 of 300 ms at 5,000 cited rows and 1 s at 100,000 per pair.

#### Scenario: The statements do not grow with the rows

- **WHEN** a person is cited by four rows, and then by forty-four
- **THEN** the entry costs the same two statements over its cited rows both times

#### Scenario: A collection that is no ledger adds no statement

- **WHEN** the vault gains a collection with a link field whose manifest declares no `subject`
- **THEN** once its manifest has been read, a call runs as many statements as before

#### Scenario: A whole call runs a fixed number of statements

- **WHEN** the benchmark ledger serves one pair on typed rows, at 5,000 and at 100,000 cited rows
- **THEN** the number of statements stays the same at both row counts, for served calls and gated calls in each encoding

### Requirement: Recall carries the owner's dated agenda
Every recall that is not withheld SHALL carry an `agenda` block for the owner, whatever the turn resolves, except
as "The agenda states what it could not check" says for a vault that keeps its collections in files. Its
parts SHALL be `today`, `waiting` (status declares `awaits`, any date), `overdue` (past `due`, or past the end
of a window with no start), `next_days` (the next seven days) and `ended_open`. A row SHALL appear in the first
part, in that order, whose rule it meets.

#### Scenario: An untopical question gets the agenda
- **WHEN** the owner asks "What do I have on today?" and recent activity is all engineering work
- **THEN** the reply carries the agenda with that day's windows, awaited items, overdue items and the next seven
  days, each with its state and id

#### Scenario: An approval awaited beyond the horizon
- **WHEN** an open item in an `awaits` status is dated ten days ahead
- **THEN** it appears under `waiting`

#### Scenario: An item retracted from its plan
- **WHEN** a dated item or row is retracted
- **THEN** the next agenda does not list it

### Requirement: The agenda reads the owner's local day
`today` and the day bounds SHALL be the owner's local date in their `time_zone`. A `date` value SHALL be compared
with the local date. A `datetime` value SHALL be compared as a UTC instant against the bounds of the local day,
and one without an offset SHALL be read as UTC.

#### Scenario: Ahead of UTC
- **WHEN** the owner's zone is three hours ahead of UTC and an appointment starts at 23:30 local time
- **THEN** it appears under the local date on which it starts

#### Scenario: Behind UTC
- **WHEN** the owner's zone is America/New_York and an item's window is the date 12 December
- **THEN** the item is not listed as today on 11 December, whatever the UTC clock reads

### Requirement: Agenda rows are exact
Each agenda part SHALL carry an exact count. A row SHALL carry its title or label, its status or state value, its
dates and an id that the read and edit tools accept. A Planning item SHALL count only while its status class is
`open`; a status with no readable class SHALL be left out and named as unchecked. A Records row SHALL count unless
its `state` is in `closed_states`; such rows SHALL be counted as left out. Records rows SHALL never count as
overdue.

#### Scenario: An ended window is not overdue
- **WHEN** an open item's window, which has a start, ended yesterday and it has no `due`
- **THEN** it is counted under `ended_open` and not under `overdue`

#### Scenario: A cancelled appointment
- **WHEN** a declared appointment's `state` is in its collection's `closed_states`
- **THEN** no list shows it, and the block counts it as left out

#### Scenario: A status with no readable class
- **WHEN** an item's status is not in the Planning values the caller can read
- **THEN** the item is in no list, and the block names that status as unchecked

#### Scenario: An open-ended window
- **WHEN** an open item has `window_start` and no `window_end`
- **THEN** it is dated by its start day alone: it is listed on that day and never counts as ended

#### Scenario: A window with only an end
- **WHEN** an open item has `window_end` and no `window_start`
- **THEN** it is a due date: listed in next days within the seven days before its end day, in today on that day,
  and in overdue after it

### Requirement: The agenda states what it could not check
The agenda SHALL state the time zone it used, or that it used the UTC date. It SHALL name each declaring collection
that is warming, busy or unavailable, and each Planning collection that declares no dates. A vault that
keeps its collections in files has no date index and SHALL get no block; a store vault whose store cannot be read
SHALL get an unavailable one. It SHALL never present an unknown as an
empty list.

#### Scenario: Some collections live in files
- **WHEN** a store vault also holds a file-backed plan or a file-backed Records collection that declares `dated`
- **THEN** the agenda states that its counts cover the store and that it did not check file collections

#### Scenario: The Planning status registry could not be read
- **WHEN** the Planning status registry is unavailable
- **THEN** the agenda names the affected plans as unchecked and still shows the Records it could read

#### Scenario: A day with nothing dated
- **WHEN** nothing is dated for the day and nothing is waiting or overdue
- **THEN** the agenda says so plainly, still names what it could not check, and invents nothing

### Requirement: The agenda takes reserved, bounded room
Recall SHALL reserve the agenda's serialized size first, and the dated parts SHALL fit a quarter of `limit_chars`.
`agreed_undated` SHALL NOT cost a dated row: it takes the room they leave, and at least seven tenths of that quarter.
Marks and `raise_rule` come on top. In short room the part SHALL cut its names, rows 3 and 2, `read`, `declare`,
then row 1. The agenda SHALL report cut rows and their collections. Only counts, `more`, `put_off`, the rules and
unchecked coverage MAY exceed the cap.

#### Scenario: A full map still leaves the agenda its room
- **WHEN** the turn's map would fill the whole reply
- **THEN** the agenda keeps its reserved room, and the map is shortened

#### Scenario: The smallest budget
- **WHEN** a recall asks for `max_chars` 500
- **THEN** the agenda keeps its exact counts, says how many rows were cut, and preserves unchecked coverage

#### Scenario: A tight reserve with many dated rows
- **WHEN** twelve dated rows and three agreed follow-ups do not fit the reserve
- **THEN** the agenda keeps the dated rows that it keeps in a vault with no follow-ups
- **AND** the third and second follow-ups go first, then `read`, then the first follow-up
- **AND** `more` still equals the count minus the rows served

#### Scenario: The cut keeps a short move beside the count
- **WHEN** the cut leaves no row of the part, and `more` counts its items
- **THEN** the short `move` stays beside `more`, so the agent that knows the items exist also knows when never to raise them
- **AND** the reply stays within its own limit at the smallest budget

### Requirement: The agenda is read first
The agenda block SHALL follow `positions` and precede every other block. `user_summary` SHALL carry one line of
the agenda's counts. The compact reply SHALL keep the agenda, including its warming and unavailable states.
The hook SHALL shorten unchecked details before dropping known counts. If only a status line fits, the hook SHALL
still say whether the agenda is incomplete or unavailable.

#### Scenario: Order and summary
- **WHEN** a recall carries positions, an agenda and a map
- **THEN** the agenda follows the positions, precedes the map, and `user_summary` carries its counts

### Requirement: The limits agree with the agenda
The `limits` of a recall SHALL NOT say that Planning items were not read for a collection that the agenda read.
Because the agenda shows only a plan's dated and waiting items, `limits` SHALL say so for that plan and keep
the route to its other items.

#### Scenario: A plan the agenda read
- **WHEN** the agenda read a plan collection and the packet body did not
- **THEN** `limits` says the agenda shows only that plan's dated and waiting items, and names the tool for the rest

#### Scenario: The agenda compresses its plan names
- **WHEN** the agenda cannot name which reached plans it checked
- **THEN** `limits` says their coverage is unclear and gives the route to read them

### Requirement: Hook sessions carry the agenda
A client that takes recall context from its hook SHALL still receive the agenda's counts and rows, within the hook's
ceiling. The hook SHALL order its lines as heading, marked rows, `raise_rule`, other dated rows, ended-but-open line,
part header, `move`, row 1, `declare`, rows 2 and 3. It SHALL cut the dated lines and the part's lines apart, with the
block's own rooms. `move` SHALL show whenever a part row shows, and not without one. Its part list SHALL name each
part that recall names.

#### Scenario: A hook session asks what is on today
- **WHEN** a hook-driven session receives its session context
- **THEN** the context carries the agenda's counts and rows

#### Scenario: A hook session with agreed follow-ups
- **WHEN** a hook-driven session starts and the owner has agreed follow-ups with no date
- **THEN** the context carries the dated lines, then the header with the follow-ups' count, the `move` line and the
  rows

#### Scenario: A hook session with marked items
- **WHEN** a hook-driven session starts, and the agenda holds a marked item in `next_days`, an unmarked one in `today`
  and agreed follow-ups
- **THEN** the context carries the marked item's line, the raise rule, the unmarked item's line, and then the
  follow-ups' header, their `move` line and their rows

#### Scenario: A hook session with a gap
- **WHEN** a hook-driven session starts and a plan declares no `vault_owner` and holds an agreed, open item with no
  date
- **THEN** the header carries the gap counts, and the context holds no separate gap line
- **AND** in short room the header may give the gaps as a count of items and a count of collections, with no reason

#### Scenario: A hook session with a short ceiling
- **WHEN** the hook's ceiling leaves room for fewer lines than the agenda holds
- **THEN** the context keeps the dated lines that it keeps in a vault with no follow-ups
- **AND** the part drops its third and second rows, then `declare`, then its first row with `move`
- **AND** a raise rule past its own room takes the room of the follow-ups, and one that still does not fit is left out

#### Scenario: A client cap cuts the session context again
- **WHEN** the client's own cap is smaller than the rendered session context
- **THEN** the hook trims the skills and collections list before it trims the agenda
- **AND** the hook trims follow-ups before dated lines
- **AND** the notice about omitted context can displace several short dated lines when the day alone would just fit

#### Scenario: No room beyond the dated room
- **WHEN** the hook has no room left beyond the dated lines' room
- **THEN** the heading still counts the follow-ups and their gaps, and those words are all that may cost a dated line

### Requirement: Only the owner receives the agenda
The agenda SHALL reach only the owner audience.
- When the owner's connector has a ceiling, or the boundary read fails, the block SHALL say `available: false`
  with the reason.
- A caller who is not the owner SHALL receive no block.
- The final egress filter SHALL apply to the block.

#### Scenario: A shared reader
- **WHEN** a caller who is not the owner recalls
- **THEN** the reply carries no `agenda`

#### Scenario: An owner with a ceiling
- **WHEN** the owner's connector has a ceiling
- **THEN** the agenda says `available: false` with the reason

### Requirement: A lead's own recording can qualify in recall

Recall SHALL first score the pages that compiled leads outside the turn slice list by path in a source field, whatever their rank. A listed audio or video page that the caller's admission legs pass SHALL qualify when its best row beats chance for the rows of the lead's own recordings. The first such lead SHALL carry its best qualifying recording's passage, and the outcome SHALL be `attached`. The next requirement's test SHALL apply only when no lead's recording qualifies.

#### Scenario: Many pages outrank the recording's line

- **GIVEN** a compiled lead lists a timed recording whose transcript is in another language than the turn
- **WHEN** more admitted pages than the lead limit score above the recording's best row
- **AND** that row beats chance for the rows of the lead's own recordings
- **THEN** the lead carries `recording_passage`, and the outcome is `attached`

#### Scenario: The lead's recording matches only by chance

- **WHEN** a compiled lead lists a timed recording, and no row of it beats chance for the turn
- **THEN** the lead carries no passage from it

#### Scenario: The turn slice serves the lead

- **WHEN** the turn slice serves a compiled page that lists a recording
- **THEN** that page carries no passage

### Requirement: A recording can qualify by the dense reading in recall

When no lead's own recording qualifies, recall SHALL test the rows of pages outside the context catalogue against the dense reading's own chance threshold. An audio or video page that passes the caller's admission legs, except catalogue eligibility, SHALL qualify when its best row clears that threshold. That row SHALL also rank within the lead limit among the admitted catalogue pages and admitted recordings.

#### Scenario: A recording within the lead limit

- **WHEN** a readable recording's best row clears the threshold, and fewer admitted pages and recordings than the lead limit score higher
- **THEN** the recording qualifies

#### Scenario: A recording past the lead limit

- **WHEN** as many admitted catalogue pages as the lead limit score above a recording's best row
- **THEN** the recording does not qualify

#### Scenario: A recording behind the read cap

- **WHEN** more admitted outside pages than the lexical lane's candidate depth clear the threshold above a recording's best row
- **THEN** the step reads no further, and the recording does not qualify

#### Scenario: A recording that the caller may not read

- **WHEN** a recording's best row clears the threshold, and the caller's view hides the recording
- **THEN** the recording does not qualify, and it takes no rank

#### Scenario: A reading without a threshold

- **WHEN** the dense reading produced no scores, or too few admitted rows to calibrate its threshold
- **THEN** no recording qualifies, and the outcome is `dense_unavailable`

### Requirement: A cited recording's passage rides the page that cites it

Recall SHALL serve a qualifying recording's passage only on a catalogue-eligible compiled page that lists it by path in a source field, as search reads one. It SHALL take the best-scoring such recording. A citing lead SHALL carry the passage, or the selected method that serves that lead in its place. Otherwise the best-scoring citing page SHALL join the leads with it, in the last place of a full list. A call SHALL serve at most one passage, and a recording SHALL never be a lead.

#### Scenario: The citing page is a lead

- **WHEN** a recording qualifies, and a lead lists it in a source field
- **THEN** that lead carries `recording_passage`, and the outcome is `attached`

#### Scenario: The citing page fused past the lead limit

- **WHEN** a recording qualifies, the lead list is full, and no citing page is a lead
- **THEN** the best-scoring citing page takes the last place and carries `recording_passage`
- **AND** the outcome is `brought_in`, `cited_recording.displaced` names the displaced lead, and the block reports `lane_truncated`

#### Scenario: A brought-in page loses its passage

- **WHEN** a citing page joined the leads, and the room or the projection's deadline then leaves its passage out
- **THEN** the page keeps its place, the outcome is `left_out`, and `cited_recording.displaced` still names the displaced lead

#### Scenario: No page cites the recording

- **WHEN** a recording qualifies, and no catalogue-eligible compiled page lists it by path
- **THEN** no item carries a passage, and the outcome is `not_cited`

#### Scenario: Only the turn slice serves the citing page

- **WHEN** a recording qualifies, and the turn slice serves its only citing page
- **THEN** no item carries a passage, and the outcome is `left_out`

### Requirement: The recall passage keeps whole timed lines within the reply's room

Recall SHALL cut the passage once from the projected recording, from the matched timed line on. It SHALL keep whole timed lines with their times and speaker labels, and leave out withheld spans. The passage SHALL count against the task-context allowance. Its matched line SHALL be seated after the selected methods and their contracts, cut to the size of its carrying item when longer and marked incomplete. Later lines SHALL take only room that the leads leave.

#### Scenario: The passage opens on the matched line

- **WHEN** an item carries `recording_passage`
- **THEN** its text starts with the matched line's time, `at` equals that time, and `read_memory` at its `offset` starts with that line

#### Scenario: The passage takes room from leads

- **WHEN** the room cannot hold every lead once the matched line is seated
- **THEN** `cited_recording.evicted` names each lead that the room did not hold, and the block reports `budget`

#### Scenario: The matched line does not fit

- **WHEN** the room cannot hold even the cut matched line
- **THEN** no item carries `recording_passage`, the outcome is `left_out`, and the block reports `budget`

### Requirement: A recall passage names its transcript

`recording_passage` SHALL carry the recording's `extracted_by`, `speaker_verification` and `asr_language` front-matter values when the page has them, unchanged. It SHALL also say that its lines come from the cited recording's machine transcript.

#### Scenario: A transcript with a recorded engine

- **WHEN** a recording's front matter names `extracted_by` and `asr_language`
- **THEN** `recording_passage` carries both values as the page holds them

### Requirement: The final guard rechecks the cited recording with its carrier

An item that carries a passage SHALL pass the final guard only when its recording also passes the same recheck. A failed recheck SHALL withhold the whole block, as a failed lead does. Under the deadline, the guard SHALL keep the item and its passage only when both rechecks passed, and drop both otherwise. The served context SHALL record the recording, so that a later read of it counts as a read of served context.

#### Scenario: The recording changes before the guard

- **WHEN** a recording's raw text changes between projection and the final guard
- **THEN** the task-context block is withheld, and it reports `lane_failed`

### Requirement: Recall reports the cited recording step

The task-context block SHALL carry `cited_recording.outcome`, which the compact reply SHALL place in its diagnostics part. The outcome SHALL be one of `attached`, `brought_in`, `left_out`, `none_qualified`, `not_cited`, `read_failed`, `dense_unavailable` and `skipped_deadline`. The step SHALL add no `limits` sentence: it SHALL report `budget`, `lane_truncated` or `lane_failed` when they apply.

#### Scenario: A read fails

- **WHEN** the graph cannot say which pages cite a qualifying recording
- **THEN** the outcome is `read_failed`, the block reports `lane_failed`, and the leads stay as discovery found them

#### Scenario: The deadline passes first

- **WHEN** the request deadline stops the step before it chooses a recording, or stopped the dense reading
- **THEN** the outcome is `skipped_deadline`, and `request_budget.skipped` names the step

### Requirement: Recall serves a cited recording only to full source access

Recall SHALL run the cited recording step only for a caller with full source access. Another caller's task-context block SHALL carry no `cited_recording` field and no passage.

#### Scenario: A caller without full source access

- **WHEN** a caller without full source access recalls a turn that a cited recording would answer
- **THEN** no item carries `recording_passage`, and the block carries no `cited_recording` field

### Requirement: Recall serves current rows of the collections a turn reaches

`recall_context` SHALL serve a bounded `records` block with the newest released rows, read time and `query_records` call of each collection the turn resolves, routes to by claims, names exactly by title or alias, or selects as a method. A collection reached only through a weak route (a lexical partial, an ambiguous, carried or named match, a related lead or a skills-block turn item) SHALL get a header and the call. Store-held collections SHALL be read without a collection writer.

#### Scenario: A turn names a collection

- **WHEN** a turn names a Records collection exactly, by title or alias, and the collection holds rows whose read is bounded
- **THEN** the reply serves its newest rows with keys, state fields, dates, read time and the call that reads the rest

#### Scenario: A collection is reached only through a weak route

- **WHEN** a collection reaches the turn only as a lexical partial, an ambiguous, carried or named match, a related lead or a skills-block turn item
- **THEN** the reply serves the collection's header and the call that reads it, without rows

#### Scenario: The collection is store-held

- **WHEN** the reached collection is held in the collection store
- **THEN** recall serves its rows without binding a collection writer

### Requirement: The records block is honest about what it read

The block SHALL release only rows and fields the caller may read, and SHALL never count, show, order by or hint at a withheld value. It SHALL report a partial, header-only, unavailable or skipped read as such, state an unknown total as unknown rather than zero, and mark every truncated entry.

#### Scenario: Some rows or fields are withheld

- **WHEN** the caller may not read some rows or fields of a reached collection
- **THEN** the entry serves only readable values and gives no total it cannot release

#### Scenario: The read runs out of time or the store is busy

- **WHEN** the read hits its deadline, the store refuses it, or the recall budget is spent
- **THEN** the entry or block reports partial, header, unavailable or skipped, names the call that would read the rows, and leaves the agent's own query a reader

### Requirement: The reply's limits agree with the records block

The reply's `limits` SHALL NOT say that Records were not searched for a collection whose rows the `records` block serves, and SHALL NOT say that recall never reads Records rows. It SHALL keep naming a reached collection whose entry carries no rows and the call that reads it.

#### Scenario: A collection is served and another is not

- **WHEN** the `records` block serves rows for one reached collection and only a header for another
- **THEN** `limits` names only the second collection as not searched and points at `query_records` for it

### Requirement: A served maps packet carries no empty anchors arrays

A `maps` packet that carries a `map` SHALL omit each of `recent_context`, `anchors`, `roles`, `units`, `pointers`,
`current_state`, `missing` and `ambiguity` whose value is an empty array. A non-empty array SHALL stay. An `anchors` packet
and an abstained packet that carries no `map` SHALL keep their shape.

#### Scenario: A maps packet leaves out the empty anchors arrays

- **WHEN** activation serves a `maps` packet for a turn
- **THEN** the packet carries none of `recent_context`, `anchors`, `roles`, `units`, `pointers`, `current_state`, `missing` and `ambiguity` that is empty

#### Scenario: The anchors packet keeps its shape

- **WHEN** `EXOMEM_ACTIVATION_PACKET` is `anchors`
- **THEN** the packet carries the anchors arrays as before, empty or not

### Requirement: Activation carries the owner's lowered domains
When a domain carries a `proactive_capture` value below the vault-wide one, `activate_context` SHALL attach a `capture_scopes` block beside `capture_policy`: one plain sentence per such domain, when the caller's view admits the domain registry. It SHALL name each domain by its key, never its label, and say it outranks the capture policy and every keep-unasked rule. It SHALL NOT depend on the turn, SHALL stay within 600 characters, and SHALL follow the policy's digest delivery.

#### Scenario: A lowered domain is listed
- **WHEN** the vault-wide value is silent and the domain `health` carries advisory
- **THEN** the packet carries `capture_scopes` saying health asks first and that it outranks the capture policy, and `capture_policy` is unchanged

#### Scenario: An MCP-only caller reads the list in the compact reply
- **WHEN** an MCP client with no hooks calls `activate_context` without asking for the full reply, and `health` carries advisory
- **THEN** the compact reply carries `capture_scopes` at its top level, not under `diagnostics`

#### Scenario: A label cannot reach the block
- **WHEN** an agent's own vocabulary save sets the label of `health` to several lines of text
- **THEN** the block names `health` by its key and carries none of the label

#### Scenario: A caller without the domain registry gets no list
- **WHEN** a domain carries off and the caller's view does not admit the domain registry
- **THEN** the packet carries no `capture_scopes`

#### Scenario: An over-long list ends with a pointer
- **WHEN** the sentences exceed the bound
- **THEN** the block ends with the count left out and the settings call that lists them

#### Scenario: A changed value is served once
- **WHEN** a domain's value changes after the caller received the block
- **THEN** the next activation serves the block again, and the one after does not

### Requirement: An unreadable registry is served, never cleared
When a caller's view admits the domain registry and the registry cannot be read, activation SHALL serve a `capture_scopes` block that says the owner's subject settings could not be read and that the agent asks before saving unasked. It SHALL NOT serve the cleared marker. The block SHALL follow the same budget and digest rules as a list of lowered domains.

#### Scenario: An unreadable registry is not a cleared list
- **WHEN** a caller holds a list of lowered domains and the domain overlay then cannot be read
- **THEN** the next activation serves the block that says the settings could not be read, and never the cleared marker

### Requirement: A strong Records reach gives the records block its own bound

When the turn strongly reaches at least one readable Records collection, the `records` block SHALL be bounded by `records_max_chars`, counted in charged characters as `used_chars` is, and charged outside the packet's `used_chars`, as the skills catalogue is. No other lane SHALL give up room for it. A block that holds weak routes only SHALL stay inside `max_chars`.

#### Scenario: Full lanes still leave a strong reach its rows

- **WHEN** a turn routes to a Records collection through its claims, the map and the turn slice spend all the room they are given, and the agenda and capture policy are owed
- **THEN** the packet carries the collection's entry with rows

#### Scenario: A strong reach leaves the other lanes unchanged

- **WHEN** a turn strongly reaches a Records collection
- **THEN** the map, the turn slice and the leads equal those served for the same turn without the block, and the packet's charged characters grow by at most `records_max_chars`

#### Scenario: Weak routes stay inside the packet's room

- **WHEN** every Records collection reaches the turn only through weak routes
- **THEN** the block's headers are charged inside `max_chars`

### Requirement: A turn-resolved Entity's link to a collection is a strong route

A Records collection SHALL be strongly reached when the turn reaches it by exact title or alias, a claims match, a resolved anchor or a method fit, or when the page of an Entity that the turn resolves links to it. A link from any other served lead SHALL stay weak, and its entry SHALL be a header with the call.

#### Scenario: A resolved Entity links the collection

- **WHEN** the turn resolves an Entity page, and that page links to a Records collection
- **THEN** the collection is strongly reached, and its entry carries rows

#### Scenario: A link from another lead stays weak

- **WHEN** a served lead that is not a turn-resolved Entity page links to a Records collection
- **THEN** the collection's entry is a header with the call

### Requirement: A link to a withheld collection names nothing

A link to a collection that the caller may not read, or whose release cannot be decided in time, SHALL be as if absent: no entry, title, path or next step names the collection, and it does not make another collection's name ambiguous.

#### Scenario: A link to a collection the caller may not read

- **WHEN** a served page links to a collection that a rule withholds from the caller, whether the link is strong or weak
- **THEN** the reply is the one the caller would get if the collection did not exist

### Requirement: Served Records rows say what was left out and carry an edit id only for the unrestricted owner

The `records` block SHALL give a row an edit id, the id that `query_records` returns and `edit_record` accepts, only when the unrestricted owner reads it: the owner with RAW authority, on a connection that no connector boundary limits. The row SHALL be a store row that carries its age or a versioned file row; every other row SHALL carry none. An entry that leaves out rows SHALL lead with the count shown, the total or its absence, and the call to read by page.

#### Scenario: A truncated entry names its counts

- **WHEN** the block shows the unrestricted owner 5 of 9 rows of a store collection
- **THEN** the entry's lead says it shows 5 of 9 and names the call to read by page. Each shown row carries an id that `edit_record` accepts.

#### Scenario: Only the unrestricted owner gets an id

- **WHEN** another audience, or the owner through a connector that limits it, reads a store collection's rows
- **THEN** no served row carries an id, even a row that carries its age

#### Scenario: An edit to a hidden link leaves the preview unchanged

- **WHEN** only a link hidden from the reader changes
- **THEN** the reader's preview shows the same entry as before, and the owner's edit with the id from its own read is accepted

#### Scenario: A file row carries an id for the unrestricted owner alone

- **WHEN** the unrestricted owner and another audience read the rows of a versioned file collection
- **THEN** only the owner's rows carry ids, and the owner's edit by one of them is accepted

#### Scenario: A derived or dataset row carries no id

- **WHEN** the block serves the unrestricted owner rows of a derived collection or of a dataset collection
- **THEN** no served row carries an id

### Requirement: A cut Records read gives the records_query next step

When a strongly reached collection's entry carries no rows, or fewer rows than exist, `next_action.state` SHALL be `records_query`, unless `index_warming`, `ambiguous`, `method_reset`, `task_refresh`, `refresh_cut` or `review_due` applies. `records_query` SHALL take precedence over `method_selected`, `skill_check` and every later state. A surface that cannot call the Records query SHALL get no records move.

#### Scenario: A budget cut of task context still comes first

- **WHEN** a strongly reached collection's rows are cut and the budget also cut task context
- **THEN** `next_action.state` is `task_refresh`

#### Scenario: A surface without the Records query

- **WHEN** a strongly reached collection's rows are cut on a surface that cannot call the Records query
- **THEN** `next_action` carries no records move

### Requirement: The records_query move carries the full call

The `records_query` move's `tool` and `args` SHALL hold the surface's full Records query call: the collection and, when the read reached the rows, the read's columns and order. It SHALL leave the page size to the query. Its `say` SHALL tell the agent to run the call before it says what the collection records. While a strong reach exists, the activation SHALL keep the next action's full room until the `records` block is charged.

#### Scenario: Rows cut by the block's bound give the query

- **WHEN** a strongly reached collection's rows exceed the block's bound and the catalogue is listed on the same turn
- **THEN** `next_action.state` is `records_query`, and its `args`, run as given, return the rows the entry would have shown, then the rows it left out, with the same columns, subject to the query’s row size limit

#### Scenario: A selected row exceeds the query limit

- **WHEN** the first selected store row exceeds the page limit before recall shortens its values
- **THEN** recall reports the read as unavailable and says to request fewer columns
- **AND** a query that reaches an oversized row at the start of any page reports the size limit

#### Scenario: An oversized row follows the preview

- **WHEN** a selected row beyond the preview exceeds the query limit
- **THEN** the lead describes paging without promising every row will fit
- **AND** the query returns the preceding rows and a continuation before reporting the size limit on the next page

### Requirement: A collection served whole is not called partly read

When the `records` block serves every row and value of every collection that the turn reached, and the recall was incomplete, `limits` SHALL say that the reply holds every row of those collections. It SHALL still point at `query_records` for what the person has beyond those rows. It SHALL NOT say that recall served only their newest rows.

#### Scenario: Every row is in an incomplete recall

- **WHEN** the block serves all five rows of the only reached collection and other leads did not fit the reply
- **THEN** `limits` says that the reply holds every row of that collection, and points at `query_records` for anything beyond those rows

### Requirement: Served Records rows say how current they are

A row that the `records` block serves SHALL carry `changed` under the row-age rules of the `records` capability, or state that its age is unknown. The entry sentence SHALL name at most the three most recently changed served rows whose date-passed note fires, under the same rules, and SHALL count the rest. A date that the row shows in its key SHALL fire the note as a date value does.

#### Scenario: Many passed dates are capped
- **WHEN** five served rows carry a date-passed note
- **THEN** the entry sentence names the three most recently changed and says two more carry the note

#### Scenario: A derived collection's ages are unknown

- **WHEN** the block serves rows of a derived collection, whose rows keep no write time in the store
- **THEN** the entry states once that their ages are unknown, and no row carries `changed`

#### Scenario: A held-back link is named as the reason

- **WHEN** a reader who reads every field, but from whom egress may hold back a link, reads a collection with a link field
- **THEN** no row carries `changed`, and the entry says that a link that may be held back is the reason

#### Scenario: A date passed since the row last changed

- **WHEN** a served row's `date` field holds a value that passed yesterday, and the row last changed last month
- **THEN** the entry sentence names the row, the field, its value and the row's last change, and does not say that it renewed or ended

### Requirement: A thread leads once, by its newest revision

Before the lanes are fused, each task-discovery lane SHALL count a hit on a thread revision as a hit on the newest revision of that thread that the caller may be served, by thread order and then entry id as the map orders a thread. It SHALL count it once, at the best rank any revision of the thread reached in that lane. Older revisions SHALL stay searchable, so their words still reach the thread.

#### Scenario: Replaced revisions do not crowd out the current one

- **WHEN** a thread holds twenty revisions of one session's work, each replaced by the next, and only the newest says the work is delivered
- **AND** the turn names the work and asks for its state
- **THEN** the leads hold the newest revision
- **AND** no other revision of that thread

#### Scenario: The dense reading is unavailable

- **WHEN** the same turn runs with only the keyword reading
- **THEN** the leads still hold the newest revision and no other revision of that thread

### Requirement: A lead whose page is no longer current says so

A task lead whose page is no longer current, by the rule that decides a page's currency for its methods, SHALL carry `current: false` and the reason "Retrieval lead that is no longer current; read it only for its history." A current lead SHALL carry neither `current` nor `successor_ref`, and its bytes SHALL NOT change. The compact reply SHALL keep both fields on a lead.

#### Scenario: A replaced note still leads

- **WHEN** the turn reaches a compiled note that a later note replaced
- **THEN** its lead carries `current: false` and a reason that says it is no longer current
- **AND** the compact reply keeps the mark

### Requirement: A replaced lead names its successor only to a caller who may see it

For a caller from whom no source is withheld, a lead that is no longer current SHALL carry `successor_ref` when its page's `superseded_by` chain, followed through the first link of each page for at most 16 links, ends at a current page that the caller may be served, as may every page on the way. Its reason SHALL then name that ref, quoted. A caller from whom a source is withheld SHALL get the marks only when the page's own status retires it, and never `successor_ref`.

#### Scenario: The successor is named

- **WHEN** the turn reaches a compiled note whose `superseded_by` names a current note
- **THEN** its lead carries that note's ref as `successor_ref` and a reason that names it
- **AND** the compact reply keeps `successor_ref`

#### Scenario: A restricted caller learns of no page it may not see

- **WHEN** a caller from whom sources are withheld is served a lead whose `superseded_by` names a page withheld from it
- **THEN** the lead carries no `successor_ref`
- **AND** it carries no `current` field unless the page's own status retires it

### Requirement: The default connector reply fits the size asked for

The JSON text that the connector returns for a default `activate_context` call SHALL be at most the clamped `max_chars` long. Keys, escapes, the store block and every notice count, also one that the transport adds after the tool returns. This bound comes after each block's own bound. A reply that already fits SHALL be unchanged, byte for byte, unless it owes the saving policy. REST, the CLI and `response_detail="full"` SHALL NOT be cut.

#### Scenario: A short reply from a memory with many skills

- **WHEN** a caller asks for 2,500 characters and the skills list alone is longer
- **THEN** the whole returned text is at most 2,500 characters long

#### Scenario: Escaped and non-Latin text

- **WHEN** the leads hold quotes, tabs, newlines and non-Latin text
- **THEN** the returned text, with its escapes, is at most `max_chars` long

#### Scenario: A notice arrives after the packet

- **WHEN** a service notice, a disk warning or a save notice joins the reply
- **THEN** the reply with that notice is at most `max_chars` long

#### Scenario: A small memory

- **WHEN** the whole reply is shorter than `max_chars` and the caller holds the saving policy
- **THEN** the caller gets the same text as before this bound existed

#### Scenario: Full detail

- **WHEN** a caller asks for `response_detail="full"` with `max_chars` 500
- **THEN** the reply holds the whole released packet

### Requirement: The fit reads only the released packet

The connector SHALL fit the packet that the serving engine released, after the terminal filter and before the transport. It SHALL use the packet's wire fields and SHALL need no other state of the engine.

#### Scenario: Two engines release the same packet

- **WHEN** two engines release equal packets for one call
- **THEN** the fitted replies are equal

### Requirement: What the turn reached outlives what rides on every call

A reply that is too long SHALL drop the skills, the map and the standing preferences, and shorten the saving policy, before the rows, positions and later leads, and those before the rules in force, the choices of an ambiguous message and the pages that it names. A list SHALL shorten from its end, never inside an item, and rows by whole collections. Freed room SHALL go back to dropped blocks, the most wanted first.

#### Scenario: A short reply holds the turn's material

- **WHEN** a reply of 2,500 characters cannot hold everything
- **THEN** the skills list, the map and the preferences are cut and the policy is shortened, and the named pages and the rules in force stay

#### Scenario: A large block leaves room

- **WHEN** the reply shortens the saving policy and the preferences that were dropped before it now fit
- **THEN** the reply holds the preferences

#### Scenario: No rule is in force

- **WHEN** the rules block holds no rule and the reply is too long
- **THEN** the text that explains the block goes before any other block, and every other field stays, an empty list too

#### Scenario: The rules could not be read

- **WHEN** the rules block says that the rules could not be read and the reply is too long
- **THEN** the text that says that rules may exist goes only after the skills list, the map and the preferences

#### Scenario: A block with rules does not fit whole

- **WHEN** the text that explains the rules block takes the room of a rule
- **THEN** one sentence on how to use a rule replaces that text before any rule is cut
- **AND** where later changes to the rules were not checked, the short text tells the agent to say that one may not be shown

#### Scenario: A block without a rule costs the only lead

- **WHEN** a rules block that holds no rule and the first lead do not both fit, also without the block's text
- **THEN** the whole block goes and `omitted` names it

### Requirement: A reply with leads holds the first one before the owner's approaches

A cut reply SHALL place the first lead before the owner's approaches for the task, and those before the other leads. An approach SHALL NOT count as a lead. Whenever the packet holds leads and the first one fits beside the shortest status, the reply SHALL hold it. For one packet, a larger reply SHALL NOT lose the first lead that a smaller one holds.

#### Scenario: A selected approach with a long contract

- **WHEN** the packet holds a selected approach and leads, and the approach leaves no room for a lead beside the whole status
- **THEN** the status takes a shorter form and the reply holds the first lead

#### Scenario: The next step names an approach that was cut

- **WHEN** `next_action` says to follow the contract of a returned method, and the reply holds the first lead but no approach
- **THEN** `next_action` names a step for what the reply holds

### Requirement: A reply never hides that a rule may exist

A cut reply that lacks a rule in force of its packet SHALL say in `limits` that rules may exist that it does not show, and how to look for them. So SHALL a reply that cut the block, or its text, of rules that were not read in full. Every form of the status SHALL carry that limit, and no step SHALL cut it. A block that was checked and holds no rule SHALL NOT cause it. A held rule SHALL count for the choice of the status form as the first lead does, and the lead SHALL win a tie.

#### Scenario: A rule was cut

- **WHEN** the packet holds two rules and the reply holds one or none, at any size
- **THEN** `limits` says that rules in force may exist that this reply does not show

#### Scenario: The rules could not be read and the text went

- **WHEN** the rules block is unavailable and the reply holds it without its text, or not at all
- **THEN** `limits` says the same

#### Scenario: Checked and none

- **WHEN** the rules block was checked, holds no rule, and is cut
- **THEN** `limits` says nothing of rules

#### Scenario: Only the short status leaves room for a rule

- **WHEN** a lead fits beside the whole status, and a lead and a rule fit beside a shorter one
- **THEN** the status takes the shorter form

### Requirement: Every reply says what may be saved unasked

A default reply to a caller without the current saving policy SHALL carry `capture_policy`, in the longest form that has room: whole, without `rules`, or one sentence each for `disposition` and, except under `off`, `link_acceptance`. A shorter form SHALL name full detail only when that holds the whole. The subjects that the owner quieted SHALL come whole. The continuity token SHALL name only a policy that was sent whole. A refusal SHALL carry none.

#### Scenario: An engine left the policy out

- **WHEN** an agenda takes the room that a packet of 2,500 characters would reserve for the policy
- **THEN** the reply still holds the disposition with its lead sentence, and the `link_acceptance` disposition with its own

#### Scenario: The rest comes when there is room

- **WHEN** a caller echoes the token of a reply that shortened the policy, and the next reply has room for the whole block
- **THEN** that reply holds the whole block, its token names the policy, and the reply after it carries none

#### Scenario: Full detail has no policy either

- **WHEN** the packet at the requested size is too small for the policy, so that full detail returns none
- **THEN** the short form does not name full detail, and `omitted` names `capture_policy`

#### Scenario: Only the policy was shortened

- **WHEN** a reply holds everything but the longer text of the policy
- **THEN** `omitted` names `capture_policy`, and `user_summary`, `limits` and `next_action` stay as they were

#### Scenario: A lowered setting

- **WHEN** the disposition is `off` or `advisory`
- **THEN** also the shortest form says that the setting outranks every keep-unasked rule

### Requirement: A fitted reply keeps its status

A fitted reply SHALL keep `user_summary` with the vault's name, `limits`, `next_action`, `later_turns`, `store`, the abstention, the continuity token, the caller's unsettled saves and an order to discard held skills. It MAY shorten them only when a find, such as a lead or a rule, would otherwise get no room: first the agenda to its counts, cut rows and unchecked coverage, marked rows last, then `user_summary`, `limits` and `next_action` to a short sentence each. An update notice then waits.

#### Scenario: The agenda gives up its rows

- **WHEN** the agenda's rows leave no room for anything that the turn reached, and none of them is marked, or the marked ones alone leave no room either
- **THEN** the agenda keeps its counts, the number of rows not shown and its unchecked coverage

#### Scenario: The first recall of a conversation on a chat surface

- **WHEN** a packet carries `later_turns` and the reply is cut at any size
- **THEN** the reply holds `later_turns`, because the engine does not offer it to a call with a token

#### Scenario: A limit names query_records and the status is short

- **WHEN** a released limit says that rows were not searched or may be missing, and `limits` takes its short form
- **THEN** `limits` still sends the agent to `query_records`, with the names of collections that were not searched

#### Scenario: Agreed follow-ups without their rule

- **WHEN** the agenda is reduced to its counts
- **THEN** neither its counts nor `user_summary` counts the agreed follow-ups, whose rule on when to raise them left with their part

### Requirement: A recall without room for what it found is a refusal

The reply SHALL be the refusal `RECALL_NEEDS_ROOM`, with the store block and a retry, when its status does not fit, or when it would hold nothing that the turn reached although the packet held some or the engine reported that it had room for no lead. The retry SHALL be the default size, or from that size on the largest size in full detail. At the largest size an engine report alone SHALL be told in `limits`, not refused.

#### Scenario: The status does not fit

- **WHEN** a request for 500 characters owes an agenda, the policy and the store block
- **THEN** the reply is the refusal with a retry at the default size

#### Scenario: The engine had room for no lead

- **WHEN** the packet holds no lead and its limits say that more matched than the reply could hold
- **THEN** the reply is the refusal, also when it would have fitted

#### Scenario: Memory holds nothing for the turn

- **WHEN** nothing matched and nothing was cut from what the turn reached
- **THEN** the reply says that nothing matched, and is no refusal

### Requirement: A cut reply says what it left out

`omitted` SHALL name each block that the reply holds in part or not at all. When memory was cut, `user_summary` SHALL say so, and `limits` SHALL say that it may still be in memory and how to get it. For cut rows, `limits` SHALL name `query_records` and say that a page search finds none. No sentence SHALL claim content that was cut. `next_action` SHALL NOT point at a block that the reply lacks, nor say that the skills are listed when only a part is.

#### Scenario: The rows were cut

- **WHEN** a reply leaves out rows of any collection, in part or whole
- **THEN** `limits` says to query the records before saying what the person has, whatever the recall itself lacked

#### Scenario: A cut reply to an ambiguous message

- **WHEN** the released summary says that `next_action` lists the choices, and the reply is cut
- **THEN** `user_summary` says that this reply lists them when it holds all, that it lists some when any was cut, and says nothing of them when it holds none

#### Scenario: A cut reply without a lead

- **WHEN** the released summary says to open a lead, and the reply holds no lead that can be opened
- **THEN** `user_summary` does not say to open one

#### Scenario: The list that the next step names was cut

- **WHEN** `next_action` points at a block that the reply no longer holds
- **THEN** it names a step for what the reply still holds, or a new recall with more room

### Requirement: Only what a reply holds counts as delivered

The continuity token SHALL NOT attest a block that the reply cut, and the served-context row SHALL NOT name what the fit cut. A notice that comes once and that the fit leaves out SHALL still be owed. A refusal delivers nothing and SHALL leave no served-context row.

#### Scenario: The next call sends the cut block

- **WHEN** a reply cut the map and the caller returns its token
- **THEN** the token does not name the map's generation, so the next recall does not call the map unchanged

#### Scenario: A vocabulary notice did not fit

- **WHEN** a reply has no room for a new vocabulary notice
- **THEN** the notice is still owed to that conversation

### Requirement: A routed collection serves its declared capture method

When a `task_context` lead is a collection manifest that declares `capture.method`, the system SHALL project the declared page as a method of the same packet, under that page's own release decision for the caller, exactly as it releases a lead. The system SHALL omit a switched-off skill even if the caller may read it. It SHALL use the existing method kinds: a live skill page as a skill item, a page that lists methods as those methods, and any other page as one page-level item with applicability `read_required` whose `read_ref` is the page's vault path, as for any served method until its approval verdict is `approved`, which replaces the path with the stable reference. The item SHALL carry the declared page's own source version, so that a revision, a retirement or a withholding of that page resets the method a client holds at the next activation through the existing generic reset, whether or not the collection still leads. The declaration SHALL be read from the manifest as released to the caller, so a caller who cannot read the manifest receives no declared method. A declared page the caller may not read SHALL be omitted exactly as a declaration naming no page, and the guarded release of the packet SHALL recheck it. Each declaring lead SHALL cost at most one source projection, and a lead that declares nothing SHALL cost nothing. A path or an Exomem reference SHALL need no link resolver. A wiki-link title, stem or short page id SHALL resolve only through the broad resolver when it is already resident and SHALL NOT build it on the turn: on a cold resolver the method is omitted for that turn, the block reports the missing reason `lane_failed`, and the build is scheduled in the background when a watcher owner can keep it current. A failure on the declared page SHALL cost the method and never the task context, and the deadline SHALL be checked before each lookup. A page that is both a lead and a declared method SHALL be served once. The page's approval verdict SHALL apply as it does to any method. Reading the method SHALL NOT grant authority to act on it.

#### Scenario: A declared plain page is served as a method to read
- **WHEN** a turn routes to a collection whose manifest declares a page with no method units
- **THEN** the packet carries one method item for that page with applicability `read_required` and the page's vault path as its `read_ref`

#### Scenario: A declared skill page is served as a skill
- **WHEN** the declared page is a live skill page the caller may read
- **THEN** the item has the skill kind, the page's name and its description

#### Scenario: A revised method page resets the held method
- **WHEN** a client holds the served method and the declared page is then edited
- **THEN** the next activation resets the held methods and serves the current page

#### Scenario: A withheld method page reaches no one who may not read it
- **WHEN** the declared page is withheld from the caller, and when it simply does not exist
- **THEN** the packet carries no method item for it and the two packets are identical

#### Scenario: A lead and its declared page are served once
- **WHEN** the declared page is also a lead of the same turn
- **THEN** the packet carries its method item once

#### Scenario: A turn never builds the link resolver
- **WHEN** a turn routes to a collection that declares its method by title or by short page id while the broad resolver is cold, and a collection that declares none
- **THEN** the turn builds no resolver, omits the declared method, serves the rest with the block `partial` and the missing reason `lane_failed`, and serves the method on a later turn once the resolver is resident

#### Scenario: A path or reference declaration needs no resolver
- **WHEN** the declaration is a vault path or an Exomem reference and the resolver is cold
- **THEN** the packet carries the method and the turn builds no resolver

#### Scenario: A failure on the method page costs only the method
- **WHEN** projecting the declared page fails transiently
- **THEN** the packet is served with its leads and without the method

### Requirement: A recall that did not finish never reads as absence

When a recall ran out of time or could not read part of memory, found no lead and kept nothing from an earlier recall, `user_summary` SHALL open by saying that memory did not finish searching and cannot say whether it holds this. `user_summary` SHALL name `search_memory` with the names or key words in the message as the next call, and so SHALL `next_action`, in place of `task_refresh`. A search that finished SHALL keep the plain sentence for no match.

#### Scenario: The deadline cuts a recall before it finds a lead

- **WHEN** a message matches only the text of one page, and the deadline arrives before task context is built
- **THEN** `user_summary` opens with "Memory did not finish searching" and does not say that nothing matches
- **AND** `next_action` points at `search_memory`

#### Scenario: A cut recall that found a lead

- **WHEN** the deadline cuts a recall that already found a lead
- **THEN** `user_summary` names the lead and `next_action` keeps `task_refresh`

#### Scenario: A finished search finds nothing

- **WHEN** a recall searched all of memory and found no lead
- **THEN** `user_summary` says that nothing in the part of memory that was searched matches

### Requirement: An unfinished recall keeps the moves that are not about leads

When a recall did not finish and found no lead, `next_action` SHALL keep a method reset, a review-due stance, a selected method and the catalogue's `skill_check`. `user_summary` SHALL still name `search_memory`.

#### Scenario: Another part failed on the turn that receives the catalogue

- **WHEN** a recall finds no lead, lists the skill catalogue, and an optional block other than task context, positions or topic profiles is unavailable
- **THEN** `user_summary` names `search_memory` and `next_action` stays `skill_check`
### Requirement: Recall marks the dated plan items to raise
The agenda SHALL mark up to three listed plan items with `raise`. An item qualifies when its end or due day is past, today or within the next seven days, in `today`, `waiting`, `overdue` or `next_days`, and its deferral does not hold it back to a later day. A row of a Records collection SHALL carry no mark.

#### Scenario: A voucher in its last weeks
- **WHEN** a voucher's day to act by is in five days and twelve tasks were due weeks ago
- **THEN** the voucher is one of the marked items

#### Scenario: A deadline kept in the plan's own field
- **WHEN** a plan declares a `due` field and an open item is due in three days
- **THEN** the item is marked

#### Scenario: Put off to a later day
- **WHEN** an item that ends in five days holds a deferral until the day after tomorrow
- **THEN** the agenda lists the item without a mark until that day

#### Scenario: The shop never answered
- **WHEN** an item waits for an answer about an extension and its date is three days away or past
- **THEN** the item is marked

#### Scenario: Only a record is near
- **WHEN** the only row in `next_days` comes from a Records collection
- **THEN** no row is marked, and the agenda carries no rule for it

### Requirement: Two marks go to the nearest days and one is drawn
Two marks SHALL go to the items whose day is nearest to today, and of two equally near the one ahead SHALL come first. The third SHALL go to one of the others, drawn by the hash that draws the agreed items of the day. The draw SHALL take an item whose day is past only when no other is left.

#### Scenario: A task on every day
- **WHEN** a plan holds a task for each day, old tasks from last month, and a voucher whose day is six days away
- **THEN** the third mark is drawn again each day, and the voucher has the same chance as each other coming item that has no mark

### Requirement: The rule rides with the marked items
An agenda with a marked item SHALL carry one rule in `raise_rule`. It SHALL ask the agent to name the marked items once in a conversation, also when the person asks about something else, and never in a crisis turn or a session without a person. It SHALL say how to record that a thing is done, not wanted or put off. The Python agenda, the Rust agenda and the prompt hook SHALL give the same marks and the same rule.

#### Scenario: A question about something else
- **WHEN** a person asks for a recipe in an app that has the connector alone, and one item is marked
- **THEN** the answer gives the recipe and names the item in one line

#### Scenario: A crisis
- **WHEN** the person's first message is about an emergency
- **THEN** the agent does not name the item

#### Scenario: Marked items and agreed ones
- **WHEN** the agenda carries two marked items and three agreed ones with no date
- **THEN** a reply of the default size lists all five, and the hook shows all five
- **AND** the agent names at most three items in all, the marked ones first

#### Scenario: Nothing is marked
- **WHEN** no listed item qualifies
- **THEN** the agenda carries no `raise_rule`, and the rule of `agreed_undated` stays as it is

#### Scenario: The reply keeps only the counts
- **WHEN** a fitted reply takes the agenda to its counts
- **THEN** the marks and the rule go with the rows, and the counts stay

### Requirement: Marked rows are cut last
When the dated rows are cut, by their number or by room, a marked row SHALL go after every row without a mark. The marks and `raise_rule` SHALL add their own size to the agenda's room, and SHALL NOT take room from a dated row or from `agreed_undated`, except in a hook whose ceiling is too short for all.

#### Scenario: Old tasks and one voucher
- **WHEN** twelve tasks are overdue and a voucher's day to act by is in five days
- **THEN** the agenda lists the voucher, and counts the tasks that it cuts

### Requirement: A fitted reply keeps the marked rows longest
A fitted reply SHALL shorten the agenda to the marked rows, `raise_rule` and the agreed follow-ups, then to the marked rows and `raise_rule`, and only then to its counts. An own skill SHALL NOT cost a marked row.

#### Scenario: A busy day beside something that ends
- **WHEN** a day with many tasks leaves no room for a lead, and the agenda without its unmarked rows does
- **THEN** the reply holds the lead, the marked rows and `raise_rule`, and counts the rows that it does not show

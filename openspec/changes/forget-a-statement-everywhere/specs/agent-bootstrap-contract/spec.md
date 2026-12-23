## MODIFIED Requirements

### Requirement: Only the episode recorder revises a Source in place

Apart from statement removal, as the `statement-removal` capability defines it, the episode recorder SHALL be the only writer that rewrites the text of a Source. It SHALL rewrite only a page that is a recap Source in the episode folder, whose `episode` key and filename group equal the caller's recap, and SHALL refuse any other target. `edit_note`, `replace`, `supersede_note` and every other writer SHALL keep refusing Sources. The append-only guard for Sources SHALL stay unchanged for every other path.

#### Scenario: A hand edit of a recap page

- **WHEN** an agent calls `edit_note` or `replace` on a recap page
- **THEN** the call is refused as for any Source

#### Scenario: The recorder is pointed at another Source

- **WHEN** a revision targets a Source that is not the caller's episode page
- **THEN** the recorder refuses and writes nothing

#### Scenario: A confirmed removal cuts a sentence from a Source

- **WHEN** the owner confirms a removal in which a sentence of a Source is marked
- **THEN** that sentence is cut from the page and every other sentence stays letter for letter
- **AND** every other writer still refuses the page

### Requirement: A repeat recap revises the episode's one page in place and keeps the previous text in history

`episode_memory` `record` SHALL keep one page for each episode and audience group. When that page exists and the recap's digest differs from the page's `episode_digest`, `record` SHALL rewrite the page in place and, in the same atomic write, create one compiled-history entry that holds the page's exact previous bytes. The page's ref and path SHALL NOT change. Its title, body, `episode_digest`, Decided lines and `about` links SHALL follow the new recap. When the digest is identical, `record` SHALL write nothing. When another writer changed the page after the recorder read it, the write SHALL fail on the page's content hash and be read and retried once, as the recorder does today. When the episode has no page, `record` SHALL create it. `record` SHALL NOT create a second page for a revision and SHALL NOT mark any page superseded.

History entries SHALL be retained as the `semantic-write-contract` capability defines for episode pages. They SHALL be create-only, SHALL stay outside ordinary reads, indexing, titles and search, and SHALL be readable through `read_memory` with `include_history=true`. The system SHALL NOT rotate, prune or cap them. Statement removal, as the `statement-removal` capability defines it, SHALL be the only operation that changes a stored entry: it cuts the marked words, keeps the entry, and the entry then no longer reads as the exact earlier text. When the person removes the whole recap page, its history goes with it. A failed history write SHALL fail the whole revision, so that the page never changes without its previous text retained.

#### Scenario: Three recaps of one episode

- **WHEN** an agent records three different recaps for one episode key
- **THEN** one recap page exists with the third recap's text
- **AND** two history entries hold the first and second texts in recording order
- **AND** `read_memory` with `include_history=true` returns both

#### Scenario: The same recap is recorded again

- **WHEN** an agent records a recap whose digest equals the page's digest
- **THEN** nothing is written and the page and history are unchanged

#### Scenario: History does not reach search or notes

- **WHEN** an episode page has history entries
- **THEN** search, titles and the Sources catalogue list the episode once
- **AND** no history entry appears in any ordinary read

#### Scenario: A history write fails

- **WHEN** the history entry cannot be created during a revision
- **THEN** the page keeps its previous bytes and the call fails without a partial write

#### Scenario: Marked words stand in a history entry

- **WHEN** a confirmed removal marks words that stand in a history entry of a recap page
- **THEN** the entry stays in its place in the history without those words
- **AND** a history read does not call it the exact earlier text

### Requirement: Bootstrap teaches the epistemic commitments

The portable bootstrap contract SHALL include a dedicated section stating the
commitments that govern how durable knowledge may change over time, expressed as
imperative instructions rather than description.

The section SHALL state that raw captured material is append-only and MUST NOT be rewritten or deleted, except when the person asks to have a statement removed for good, that a changed conclusion SHALL be superseded rather than
overwritten so the earlier view stays readable, that a durable expectation about a
future observation SHALL be written down before its answer is known, that a verdict
SHALL be categorical, that a degree of belief SHALL be recorded as a belief unit that
names its holder, with a belief level or, only together with a basis, a probability,
and MUST NOT be recorded as a number without a holder and a basis, and that a refuted
claim SHALL keep active standing rather than being treated as superseded.

The section SHALL state that a genuine conflict between conclusions is recorded as a
typed relation and MUST NOT be silently reconciled away.

#### Scenario: The contract states the commitments imperatively

- **WHEN** a generic client reads the bootstrap contract
- **THEN** it can identify the append-only rule for raw material, the supersession rule
  for changed conclusions, the rule that an expectation is recorded before its outcome,
  the rule that a verdict is categorical, the rule that a belief number needs a holder
  and a basis, and the rule that a refuted claim stays active
- **AND** it can identify that a genuine conflict is recorded as a typed relation

#### Scenario: Reading the contract changes nothing

- **WHEN** bootstrap returns the epistemic commitments
- **THEN** no page, relation, unit, folder, or migration is created by reading them
- **AND** the response contains no vault content, path, or private project name

## ADDED Requirements

### Requirement: Answer reads serve during a parser pass

While a compatible store upgrades from an earlier parser, answer reads SHALL serve their snapshot and SHALL NOT refuse for the upgrade alone. Answer reads include search, recall, activation, and page and graph reads for display. Each answer SHALL carry the registry notice. Diagnostics SHALL mark the answer as degraded with `parser_pass` and report progress when available and permitted.

#### Scenario: An upgrade that also builds owner objects answers

- **WHEN** a release raises the owner schema together with the parser
- **AND** the store records owner objects at or past the floor that answers can read
- **THEN** search and recall serve the snapshot's rows with the registry notice and the `parser_pass` marker
- **AND** a store whose owner objects are older than the floor refuses as before
- **AND** a build whose owner objects nobody checked for this rule refuses as before
- **AND** a caller under a class policy is refused until the store proves lineage

#### Scenario: Search answers during a parser pass

- **WHEN** the pass has re-derived some pages and a caller searches with a query
- **THEN** the search returns hits from the snapshot's rows
- **AND** the answer carries the registry notice, the pass's progress and the `parser_pass` degraded marker

### Requirement: A stale parent returns only as a page hit

During a parser pass, a parent whose stored summary predates the running parser SHALL be returned only as a page hit. Its units SHALL be left out. A unit identity from an earlier parser SHALL NOT be returned.

#### Scenario: A stale parent returns as a page hit

- **WHEN** a matching page's stored summary predates the running parser
- **THEN** the page can be returned as a page hit
- **AND** none of its stored units is returned

#### Scenario: An old parent hint precedes a current unit

- **WHEN** a caller filters a graph by unit reference and an earlier parser points to another admitted page
- **THEN** the old hint cannot select the vocabulary for the current unit
- **AND** an explicit page anchor can still select its own vocabulary from its stored frontmatter

### Requirement: Nothing reads as exact during a parser pass

While a parser pass runs, an answer that a later page could change SHALL NOT read as exact. A unit filter, a unit lookup that finds nothing, a unit-edge total and a semantic count SHALL each report partial or unknown, never an exact empty answer or zero.

#### Scenario: A filtered request never reads as exact during a pass

- **WHEN** a request filters units by kind during a pass and finds no unit
- **THEN** the answer is marked partial and says that stored pages are still being re-read
- **AND** a semantic count requested during the pass reads unknown

#### Scenario: A page after the cursor answers a question before the cursor

- **WHEN** a stored question has an incoming answer that the parser pass has yet to reach
- **THEN** the display omits the open mark and the open count
- **AND** a negative filter cannot match a unit solely because its incoming edges are incomplete

### Requirement: Decision reads refuse during a parser pass

A check whose result decides a write SHALL keep refusing until the parser pass finishes. This covers whether an edit drops a referenced unit, a unit move or correction, and a usage count that can remove a category.

#### Scenario: A decision read still refuses

- **WHEN** an edit during a pass would drop a unit that a stored reference names
- **THEN** the edit is refused as before the pass

#### Scenario: The old parser recorded no incoming references

- **WHEN** a caller tries to move a unit during a parser upgrade
- **THEN** the move refuses before an empty reference set can authorise it

### Requirement: Access stays current during a parser pass

During a parser pass, release decisions SHALL keep reading admission facts only at the current facts version. A caller whose access is restricted SHALL receive the registry notice without the pass's figures.

#### Scenario: A restricted caller sees no figures

- **WHEN** a caller whose access is restricted searches during a pass
- **THEN** the answer carries the notice without the pass's figures
- **AND** no page that the current admission facts withhold from that caller is returned

### Requirement: A registry pass reuses the link resolver across batches

When the resolver matches the transaction's vault triple, the batch SHALL reuse it and its page count without scanning the catalogue. Otherwise it SHALL rebuild the resolver before deriving links. A refresh with unchanged paths and titles SHALL share the maps without copying them.

#### Scenario: A multi-batch pass builds the resolver once

- **WHEN** a registry pass runs over several batches with no commit between them
- **THEN** the link resolver is built at most once for the pass
- **AND** the worker checks catalogue identity without recounting the vault in each batch

#### Scenario: A commit between batches is not missed

- **WHEN** a page commit lands between two batches of a pass
- **THEN** the next batch derives links that resolve to the committed page

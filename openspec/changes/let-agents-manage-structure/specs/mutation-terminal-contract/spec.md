## ADDED Requirements

### Requirement: A row write names the row and the collection in plain words
For a committed or replayed Records or Planning row write, `user_summary` SHALL name the row by its label and the collection by its title, and SHALL carry no vault path. The row label SHALL be the row's title field when the manifest declares one, else its natural-key values. The sentence SHALL hold for a file-backed and a SQLite-backed write alike.

#### Scenario: A row append names the row and the collection
- **WHEN** an agent appends a row keyed "Meridol Petite" and "2026-11-20" to a store-backed collection titled "Grinders"
- **THEN** `user_summary` names "Meridol Petite, 2026-11-20" and "Grinders", ends with the store name, and contains no path

### Requirement: A row label is released only under the title check
For a row that the store holds, the label SHALL be read from the row at the version the write committed, and only for a caller who reads the row whole, as "Compact Success Is The Default Projection" states. For a row in a file, the label SHALL be read from the row the request carries, or for an update from the title in the committed file under the same proof that names a page, and SHALL appear only when the Records full-release check releases every file that the write touched.

#### Scenario: A withheld key names the collection alone
- **WHEN** the release check withholds a file that the write touched
- **THEN** `user_summary` names the collection by its title and says "a row"

#### Scenario: An update names the row it changed
- **WHEN** an agent changes one field of a row titled "Panel shipment" in a collection titled "Deliveries", on either storage mode
- **THEN** `user_summary` starts with "Updated Panel shipment in Deliveries"

### Requirement: A row without a releasable label reads "a row"
A row that the title check does not name, such as a retracted one, SHALL read "a row". A part of a natural key that is a reference or an id SHALL be left out of the label.

#### Scenario: A retracted row is not named
- **WHEN** an agent retracts a row
- **THEN** `user_summary` says "a row" and the collection's title, and shows no value of the row

### Requirement: A receipt sentence is composed when the reply is projected
The stored terminal keeps ids and hashes, never titles or values, so the sentence SHALL be composed from the receipt and the vault's current state when the reply is projected: a replay of the same request returns the same sentence while the collection's title, its title field and the stored row are unchanged. A Records or Planning reply whose names do not resolve SHALL acknowledge the outcome alone and SHALL NOT fall back to a path.

#### Scenario: A replay returns the same sentence
- **WHEN** the same row write is replayed and the collection's title, its title field and the stored row are unchanged
- **THEN** `user_summary` is identical to the first reply

### Requirement: A queued save keeps the sentence that its replay composed
A queued save's stored outcome SHALL carry the sentence that its replay composed.

#### Scenario: A queued row save is reported later
- **WHEN** a queued row save commits and the agent then asks for its outcome
- **THEN** the outcome carries the same sentence as a direct save of that row

### Requirement: A restructure summary states what the user keeps
A `restructure` SHALL carry a `user_summary` that states its effect on what the user keeps when a step adds, retires or restores a field, or merges, splits, retitles, retires or restores a collection. It SHALL name each collection by its title and each field by its label. A restructure of only renames, retypes or rekeys SHALL carry none. The phrasing for each step kind SHALL be defined once, beside the step definitions.

#### Scenario: An added field is stated as what is kept
- **WHEN** a restructure adds a field labelled "price" to a collection titled "Quotes"
- **THEN** `user_summary` says that "Quotes" now keeps the price, and contains no path and none of the structure words

#### Scenario: An internal-only restructure has no summary
- **WHEN** a restructure only rekeys a collection
- **THEN** the reply carries no `user_summary`

#### Scenario: The agent's own unseen change is not reported
- **WHEN** an automatic restructure only rekeys a collection
- **THEN** the receipt's `say` tells the agent not to mention it, and a rekey that the user chose carries no such line

### Requirement: A collection's lifecycle write names it by its title
For a committed or replayed create, revise or rebaseline of a Records or Planning collection, `user_summary` SHALL name the collection by its title and SHALL carry no manifest path. The title is the one the committed manifest holds.

#### Scenario: A create names the collection and no path
- **WHEN** an agent creates a collection titled "Grinders"
- **THEN** `user_summary` names "Grinders" and contains no manifest path

### Requirement: Composed summary words name no structure
The words that the server composes in these summaries SHALL NOT name the layer or the structure: Records, Planning, collection, schema, manifest, entity or field. A title the user or the agent chose is not composed text. For these writes, this capability's summary requirements SHALL take precedence over the path wording of "Compact Success Is The Default Projection". The stored terminal and the structured receipt fields SHALL stay unchanged, and the CLI and REST projections MAY keep the path.

#### Scenario: The agent surface carries no path and the CLI may
- **WHEN** a Records row write is projected for an agent over MCP, and again for the CLI
- **THEN** the MCP `user_summary` carries no path and no structure word, and the CLI projection may keep the path

### Requirement: The narration rule keeps to the user's words
`mutation_terminal.NARRATION_RULE` SHALL also tell the agent to speak of the user's things in their words, never of collections, Records, Planning, schemas, entities or paths, and to leave a change with no `user_summary` unmentioned unless asked. Each carrier of the rule SHALL hold these words with the rest of it. The capture workflow skill SHALL also tell the agent to speak of the user's things in their words.

#### Scenario: The rule keeps internals out of replies
- **WHEN** `NARRATION_RULE` is read
- **THEN** it tells the agent to speak of the user's things in their words, never of collections, Records, Planning, schemas, entities or paths, and to leave a change without a `user_summary` unmentioned unless asked

### Requirement: A refused write asks for a quiet repair
The message of every refused write that ends with the rule for failed writes SHALL also tell the agent to write nothing about a repair, also not between calls, and to tell the person when the write cannot succeed. It SHALL NOT ask for a resend, because the same rule ends an answer whose outcome is unknown.

#### Scenario: A repaired call leaves no note for the user
- **WHEN** the server refuses an `add_record` for an argument that the agent can correct
- **THEN** the message names the correction and tells the agent to write nothing about it

#### Scenario: A write that cannot succeed is told
- **WHEN** a refused write has no correction that the agent can make
- **THEN** the message tells the agent to tell the person

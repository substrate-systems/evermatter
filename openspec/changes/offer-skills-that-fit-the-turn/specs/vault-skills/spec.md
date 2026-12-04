## ADDED Requirements

### Requirement: Skills are served through the MCP skills extension

To callers from whom egress can withhold nothing, the server SHALL declare the MCP skills extension and list each visible, live skill, 100 per page, with its `skill://<name>/SKILL.md` URI, frontmatter and folder-file manifest, each digest over the bytes served.
The served `SKILL.md` SHALL be the page followed by a delimited trailer that renders its `skill` block. A restricted caller SHALL get an empty list; an unlisted skill or file SHALL read as not found.

#### Scenario: A client lists an Evermatter skill
- **WHEN** the vault holds the visible, live skill `plan-a-trip` and a client that declared the extension sends `skills/list`
- **THEN** the list holds `skill://plan-a-trip/SKILL.md` with the skill's frontmatter and its folder files

#### Scenario: A restricted caller keeps the catalogue route
- **WHEN** a caller from whom egress could withhold a page sends `skills/list`
- **THEN** the list is empty, and `skills/get` and `resources/read` for any skill fail as not found

#### Scenario: A served skill carries its follow text and linked skills
- **WHEN** a client reads `skill://plan-a-trip/SKILL.md` and the skill links the skill `book-a-train`
- **THEN** the bytes are the page followed by the trailer holding the follow text and naming `book-a-train` as a skill from this server, and their digest equals the one listed

#### Scenario: Turning skills off removes them from the extension
- **WHEN** a deployment sets `EXOMEM_ACTIVATION_SKILLS=off`
- **THEN** `skills/list` holds no skill

#### Scenario: A new skill is listed without an install
- **WHEN** an agent writes a new skill page and a client then sends `skills/list`
- **THEN** the list holds the new skill

### Requirement: A skill name outside the Agent Skills format is an owner finding

Inspection SHALL report a visible skill whose `name` is outside the Agent Skills name format as an owner finding that says clients cannot list it.
It SHALL also report, each as an owner finding, a skill whose description is longer than the format's 1,024 characters and a skill whose folder passes the skills extension's limits of 512 files and 16 MiB.

#### Scenario: A badly named skill is reported

- **WHEN** a visible skill is named `Plan A Trip`
- **THEN** inspection reports that its name is outside the format and that clients cannot list it

### Requirement: The hook's native-activation render points at the catalogue

When the hook's native-activation render includes catalogue items, it SHALL also render the response's `next_action` line.

#### Scenario: The hook shows the pointer with the catalogue

- **WHEN** the hook's session-context call returns listed catalogue items and `next_action.state` `skill_check`
- **THEN** the injected context holds the catalogue and the `next_action` line

### Requirement: The skill block lists the skill's folder files

The `skill` block SHALL carry `files`: the files in the skill's folder other than `SKILL.md`, each by its path relative to the folder with the ref that the read tool opens.
It SHALL list at most 50 in path order and give the count left out. A file that egress withholds SHALL NOT appear or be counted.
A file in a folder below that holds its own `SKILL.md` SHALL NOT appear. A file that is no UTF-8 text SHALL be marked `binary` and carry no ref.

#### Scenario: An image in a skill's folder is marked binary

- **WHEN** an agent reads a skill whose folder holds `assets/map.png`
- **THEN** the `skill` block's `files` names `assets/map.png` as `binary`, with no ref

#### Scenario: A skill's reference file is listed

- **WHEN** an agent reads a skill whose folder holds `references/checklist.md`
- **THEN** the `skill` block's `files` names `references/checklist.md` with a ref that the read tool opens

## MODIFIED Requirements

### Requirement: Maps responses carry a catalogue of skills and collections

Unless `EXOMEM_ACTIVATION_SKILLS=off`, each maps response SHALL carry `skills` with `state`, `generation`, `items` and `omitted`, listing visible skill pages and then visible Records collections by manifest title.
Each item SHALL carry `kind` (`skill` or `collection`), `name`, a `summary` and a `ref` that opens its page. A skill's summary SHALL be its whole description; a collection's SHALL be its manifest body's first sentence, cut at a whole word to `skill_summary_max_chars`.

#### Scenario: A collection is listed beside the skills

- **WHEN** a vault holds two visible skills and one visible Records collection
- **THEN** the catalogue lists the two skills with their whole descriptions as summaries and then the collection with its first sentence, each with its kind, name, summary and ref

#### Scenario: A skill's fit conditions after its first sentence reach the agent

- **WHEN** a skill's description says what it does in its first sentence and when to use it in its second
- **THEN** its catalogue item's summary carries both sentences

#### Scenario: Opening an item gives its full text

- **WHEN** the agent reads an item's `ref`
- **THEN** it receives the whole skill page or collection manifest, as a native skill load would

### Requirement: The catalogue is session context with vault-owned bounds

The catalogue SHALL count against its own bound, `skills_max_chars`, and SHALL NOT reduce the response's `max_chars` allowance.
`skills_max_chars` and `skill_summary_max_chars` SHALL be vault-owned `budgets`, defaults 8000 and 200, whole numbers in 0..8000 and 40..1000.
State SHALL be `ready` for at least one item, `empty` for none, `unchanged` when the caller holds this generation, and `unavailable` when compilation fails, which SHALL leave the map, stance and turn context available.

#### Scenario: A vault sets its own catalogue bounds

- **WHEN** a vault's activation-conventions override sets `budgets.skills_max_chars` and `budgets.skill_summary_max_chars`
- **THEN** the catalogue fits within that size and cuts each collection summary at that length, and a vault with no override keeps 8000 and 200

#### Scenario: An invalid bound keeps the shipped value

- **WHEN** an override sets a bound that is not a whole number inside its range
- **THEN** the shipped value applies and `generation.conventions_findings` names the rejected bound

#### Scenario: The first turn of a conversation receives the catalogue

- **WHEN** a caller with no continuity token activates context in a vault with three visible skills
- **THEN** `skills.state` is `ready` and the block lists three items in name order

#### Scenario: A later turn does not repeat an unchanged catalogue

- **WHEN** the caller's continuity token records the current catalogue generation
- **THEN** `skills.state` is `unchanged`, the block carries the generation and no items, and it spends no catalogue allowance

#### Scenario: An edited skill reaches the next turn

- **WHEN** a skill's description changes after the caller received the catalogue
- **THEN** the next response carries a new generation and the full current catalogue

### Requirement: A skill is a method item only when selected or declared

A skill page SHALL be a method item only when the method judgment selects it or a collection manifest declares it as its capture method, in every `method_fit` state. Retrieval rank alone SHALL NOT make it one. A skill page that task discovery leads to, and that the turn slice does not cover, SHALL be a candidate with `kind: "skill"`, its `name` and its released `description` for the caller, counted against the turn-context allowance.

#### Scenario: A skill the judgment declined stays a lead
- **WHEN** `method_fit.state` is `ready`, the judgment answers with no label, and discovery leads to a skill page that the turn slice does not cover
- **THEN** `task_context.candidates` holds the skill page with `kind: "skill"`, its `name` and its `description`, and `task_context.methods` holds no item for it

#### Scenario: Without a judgment a matching skill stays a lead
- **WHEN** `method_fit.state` is `disabled`, `empty` or `unavailable` and discovery leads to a skill page that a visible skill's description covers
- **THEN** the page is a candidate and `task_context.methods` holds no item for it
- **AND** the catalogue lists the skill and `next_action.state` is `skill_check`

#### Scenario: A later turn marks the lead as a skill
- **WHEN** the catalogue arrived on an earlier turn and a later turn leads to a skill page
- **THEN** the candidate carries `kind: "skill"`, the skill's `name` and its `description`, and the hook's working-set render shows the marker and the description

#### Scenario: A lead whose description does not fit keeps its name
- **WHEN** discovery leads to a skill page and the turn-context allowance cannot hold its description
- **THEN** the candidate keeps `kind: "skill"` and its `name` without the description, and `task_context.missing` reports the budget

#### Scenario: A selected skill carries its trigger text
- **WHEN** the judgment selects a skill page
- **THEN** `task_context.methods` holds it with its full `description`, `kind: "skill"` and a `read_ref`, counted against the turn-context allowance, and the agent reads it and decides whether it applies

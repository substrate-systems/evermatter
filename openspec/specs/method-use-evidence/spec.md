# method-use-evidence Specification

## Purpose

Let the owner see whether a method that activation served was then used, from evidence the service already keeps.

## Requirements

### Requirement: The owner can see whether a served method was used

The owner served-context command SHALL report, for each method that retained served-context rows served, how often it was served and what use evidence followed each serving.
Use evidence SHALL be computed when the owner reads it, from the newest `MAX_JOINED_ROWS` (2000) retained rows that served a method and the existing local read and write logs. The report SHALL say when that cap applied. Activation SHALL do no extra work for it beyond recording the catalogue generation and references.

#### Scenario: The readout caps its join

- **WHEN** more than 2000 retained rows served a method
- **THEN** the report joins the newest 2000 and says that the cap applied

### Requirement: Records writes reach the write log

A Records item write that commits within its `record_memory` call (an item write or a bulk upsert) SHALL be logged in the write log under its collection's manifest path, as a page write is logged under its page.
An import starts a job whose batches commit later, outside the call, so the write log SHALL NOT attribute them, and the readout's meaning SHALL say so.

#### Scenario: A committed bulk upsert is logged

- **WHEN** a bulk upsert commits rows into a collection
- **THEN** the write log holds one write under that collection's manifest path

### Requirement: Use evidence is observed, not observed or unknown

For one serving, `opened` SHALL be observed when the read log holds a read of the method page, or for a skill a file in its folder, after the serving and within `METHOD_USE_WINDOW_MINUTES` (120).
`followed` SHALL be observed when the write log holds a successful write in that window to a page the method links to, into a collection whose manifest it links to, or into the collection a manifest method is. A linked page named `SKILL.md` SHALL NOT count as a destination.

#### Scenario: A collection method followed by a write into itself

- **WHEN** a selected collection is served and an item write into that collection succeeds within the window
- **THEN** the report counts that serving with `followed: observed`

#### Scenario: A write to a linked skill is not followed

- **WHEN** a skill whose only link is a second skill is served and the second skill's page is written within the window
- **THEN** the report counts that serving with `followed: unknown`

### Requirement: Use evidence never claims an absence it cannot see

Evidence SHALL be `unknown` when the log is disabled, absent or rotated past the window start, or when the window has not closed and holds no matching event. A method with no destination SHALL report `followed` as unknown.
`opened` and `followed` SHALL be reported separately, each as observed, not observed or unknown. The report SHALL say the logs belong to one host and service, not one conversation, so concurrent work by the same principal can produce the evidence.

#### Scenario: A served skill followed by a write to its destination

- **WHEN** a skill that links to a collection is served and a write to that collection succeeds 10 minutes later
- **THEN** the report counts one serving of the skill with `followed: observed`

#### Scenario: A served method with no later read or write

- **WHEN** a method that links to a page is served and the logs hold no later read of it and no write to the linked page within the window
- **THEN** the report counts one serving with `opened: not_observed` and `followed: not_observed`

#### Scenario: Disabled logging reads as unknown

- **WHEN** the read and write logs are disabled for the service
- **THEN** every serving reports `opened: unknown` and `followed: unknown`, never `not_observed`

### Requirement: Served rows record the catalogue by reference

Each served-context row SHALL record the skills catalogue's generation and the references of the skills chosen for that turn, in any catalogue state. The references of every skill the catalogue offered, listed or named only, SHALL be recorded once per generation. Only references SHALL be recorded, never names, summaries or text, and the response SHALL NOT change.

#### Scenario: An unchanged catalogue still records its turn skills

- **WHEN** a response returns the catalogue in state `unchanged` with a skill chosen for the turn
- **THEN** its row records the generation and that skill's reference, and no second copy of the offered references

### Requirement: Catalogue offers are reported as offered, never as relevant

The readout SHALL report each offered skill under `catalogue`, apart from method servings, with the rows that offered it and the reads of it within the window after an offer, each read counted once. It SHALL report no `followed` for an offer and never label one selected or relevant. It SHALL join at most the newest 2000 rows that record a catalogue and say when that cap applied.

#### Scenario: One read after several offers counts once

- **WHEN** three responses offer a skill by name only and its page is read 10 minutes after the last
- **THEN** the report counts three offers and one read, with `opened: observed`

### Requirement: An offer's state comes from its closed windows

With no read after an offer, `opened` SHALL be `not_observed` when at least one offer's window has closed and the read log covers it, and `unknown` otherwise. The report SHALL count open and uncovered offers apart. A row whose generation has no recorded offers SHALL count as unrecorded, never as no offers.

#### Scenario: A newer open offer does not hide closed ones

- **WHEN** a skill was offered three hours ago and ten minutes ago, the log covers both, and nobody read it
- **THEN** the report shows `opened: not_observed` and one open offer

#### Scenario: An offer row that was never written

- **WHEN** a row names a generation that has no recorded offers
- **THEN** the report counts that row as unrecorded

### Requirement: The catalogue readout says what it counts

The catalogue section's meaning SHALL say that reads come from any work on the host, that offers count responses rather than conversations, that a skill can also appear under methods, that catalogue collections are not counted, that a named skill keeps its first reference within one generation, that a skill delivered as a method contract is never read, and that rows from before the release that records catalogues count nothing.

#### Scenario: The meaning travels with the section

- **WHEN** the owner reads a report with a catalogue section
- **THEN** the section carries its meaning with each of those limits

### Requirement: Linked skills opened are reported apart

For each read of a skill that the readout counts, `linked_opened` SHALL be observed when the read log holds, within the window after it, a read of a skill page that the skill's body links as the `skill` block resolves links now. It SHALL follow the same states as `opened`, and a skill that links no other skill SHALL report it as unknown.

#### Scenario: A linked skill read after a catalogue skill read

- **WHEN** a catalogue skill that links a second skill is read and the second skill's page is read 5 minutes later
- **THEN** the report counts that read with `linked_opened: observed`

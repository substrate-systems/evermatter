## ADDED Requirements

### Requirement: A recap saves in full within its subject cap and body bound

`episode_memory` `record` SHALL accept a recap whose subject fits the subject cap, whose Decided list fits the Decided cap of 20 items, and whose summary and rendered body together fit the 32 KiB body bound in UTF-8, whatever each line's length. A recap past a bound SHALL get `EPISODE_TOO_LARGE`, naming the bound and the size. The wire model, tool text, writer and recap parser SHALL read the bounds from one definition. A reader that shows less SHALL clip its view, never the stored recap.

#### Scenario: A long recap saves in full

- **WHEN** an agent records a recap whose summary holds 600 characters, whose Decided list holds twelve items of 400 characters each and whose `said` list holds five lines of 500 characters each
- **THEN** `record` saves the recap
- **AND** the page holds the summary and every item and line in full
- **AND** once a compiled note cites the recap, episode coverage reads the recap and counts all twelve Decided lines as cited

#### Scenario: A recap past the body bound is refused with its size

- **WHEN** a recap's summary and rendered body together hold more than 32 KiB in UTF-8
- **THEN** `record` returns `EPISODE_TOO_LARGE`, which names the body bound and the size
- **AND** nothing is written

#### Scenario: A long summary counts inside the body bound

- **WHEN** a recap's rendered body fits 32 KiB but its summary takes the total past 32 KiB
- **THEN** `record` returns `EPISODE_TOO_LARGE`
- **AND** nothing is written

#### Scenario: The Decided list keeps a count cap

- **WHEN** a recap's Decided list holds 21 items
- **THEN** `record` returns `EPISODE_TOO_LARGE`, which names `decided` and the cap of 20
- **AND** nothing is written

#### Scenario: The subject keeps its cap

- **WHEN** a recap's subject is longer than the subject cap
- **THEN** `record` returns `EPISODE_TOO_LARGE`, which names `subject` and the cap

#### Scenario: A recap that the earlier caps accepted keeps its bytes

- **WHEN** an agent records again a recap that the earlier per-line and per-list caps accepted
- **THEN** its rendered body and its `episode_digest` are the same as before
- **AND** `record` writes nothing

#### Scenario: The tool schema states the writer's bounds

- **WHEN** a client reads the `save_episode` tool schema
- **THEN** the subject's maximum length is the writer's subject cap
- **AND** the Decided list's maximum count is the writer's Decided cap
- **AND** the `about` list's maximum count is the number of entries that the writer reads, `MAX_ABOUT_ENTRIES`
- **AND** the summary, the items and the `said` lines carry no maximum length, and the worked-on, open and `said` lists carry no maximum count

### Requirement: A recap line and a note summary fold their line breaks

`episode_memory` `record` SHALL fold each line break (CR, LF, U+2028 or U+2029) and each tab in a recap line into one space before it collapses runs of spaces. `remember` SHALL fold a note summary the same way. The fold keeps every word and loses the line layout. A line that holds any other control character or a bidirectional override SHALL get `EPISODE_INVALID`, naming the field, the item's position and the code point.

#### Scenario: A line break inside a line saves as a space

- **WHEN** a Decided item holds the text "first part", a line break and "second part"
- **THEN** `record` saves the item as "first part second part"

#### Scenario: A bidirectional override is refused by name

- **WHEN** the third Decided item holds U+202E
- **THEN** `record` returns `EPISODE_INVALID`, which names `decided`, item 3 and U+202E
- **AND** nothing is written

#### Scenario: A note summary with a line break saves as one line

- **WHEN** an agent saves a note whose summary holds "first part", a line break and "second part"
- **THEN** `remember` saves the summary as "first part second part"
- **AND** the note contract refuses nothing for the line break

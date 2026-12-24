# Delta for context-activation

## ADDED Requirements

### Requirement: A lead gives fitting lines of its page

With the setting for page lines on, a lead of the task context or an item of the turn slice SHALL hold in `lines` the lines of its page that fit the request best, in page order and with their headings, for the first eight pages that these lists name. `more_lines_on_page` SHALL count the lines that are not shown. A page SHALL give its lines once. With the setting off, the reply SHALL be byte for byte the reply without this requirement.

#### Scenario: The answer stands further down on a named page

- **WHEN** the request asks for the size of a filter and a lead about the kettle has that size in its ninth list item
- **THEN** the lead holds that list item whole in `lines`, with its heading

#### Scenario: A page without a match

- **WHEN** no line of a named page holds a word of the request beyond the page's title
- **THEN** its lead holds no `lines`

#### Scenario: The time of the request runs out

- **WHEN** the activation has no time left for the lines
- **THEN** the reply is the one that it gives with the setting off

### Requirement: The rarest words of the request pick the lines

A line SHALL rank by the rarity of the request's words that it or its heading holds. Words of the page's title SHALL NOT count. All lines of a reply SHALL hold at most 3,000 characters, and the strongest SHALL take the room first.

#### Scenario: Every line holds the title's words

- **WHEN** the request names the page's subject and one rarer word that a single line holds
- **THEN** that line is given and lines that share only the title's words are not

### Requirement: A line is whole and shows its standing

A line SHALL be a whole list item, paragraph or table row. A longer one than the limit SHALL keep whole sentences around its match and mark what was left out. A statement that is replaced, expired, unsure, disputed or due for review SHALL say so on its line in every form of the reply, and one whose state could not be proven SHALL say that. Ordinary text SHALL carry no such mark. A line without room for its marks SHALL be left out.

#### Scenario: A replaced line fits the request

- **WHEN** the best match is a statement that a later one on another page replaced
- **THEN** the line carries the mark that it was replaced

#### Scenario: A long paragraph

- **WHEN** the match stands in the middle of a paragraph above the limit
- **THEN** the line holds whole sentences around the match and marks both ends

#### Scenario: The compact reply

- **WHEN** a client asks for the compact reply and a given line is unsure
- **THEN** the compact reply holds the line with the mark that it is unsure

### Requirement: Lines respect what the caller may read

The lines SHALL be read before the terminal filter, and the filter SHALL decide them again with their page. A page that the caller may not read in full SHALL give no line and no count, and a withheld unit SHALL change nothing in the reply.

#### Scenario: A page held back from the caller

- **WHEN** a caller with restricted rights is named a page of which it may read only an excerpt
- **THEN** its lead holds neither `lines` nor `more_lines_on_page`

#### Scenario: Access is withdrawn while the recall runs

- **WHEN** a page's release is withdrawn after its lines were read and before the reply leaves
- **THEN** the reply holds none of its lines

### Requirement: Lines change nothing outside the two lists of pages

The connector's compact reply with lines SHALL be the reply with the setting off, with lines put on the pages that it names, and at most `max_chars` long. The lines SHALL take at most two fifths of `max_chars`. The reply SHALL name the same pages in the same order. Every field outside `task_context` and `turn_slice` SHALL be equal in both replies, except the continuity token. When no line fits, the replies SHALL be equal.

#### Scenario: A default reply

- **WHEN** a recall at the default size names six pages and one line on the third answers the request
- **THEN** the third lead holds that line whole, and the reply is at most `max_chars` long

#### Scenario: Rules in force and the agenda

- **WHEN** the reply with the setting off holds three rules in force and an agenda and fills `max_chars`
- **THEN** the reply with lines holds the same rules, the same agenda and the same next step

#### Scenario: A page that the cut left out

- **WHEN** the cut leaves out the seventh lead, and a line of its page fits the request
- **THEN** the reply names neither that page nor its line

#### Scenario: A reply that was not cut

- **WHEN** the reply with the setting off is shorter than `max_chars` and was not cut
- **THEN** lines take only the room that is left, and every description and link stays

### Requirement: Descriptions and links make room for lines in a cut reply

In a cut reply, room for lines SHALL come first from the descriptions of the items in the two lists and then from their links, each only when more lines fit by it. Omitted links SHALL be counted in `links_omitted`. A first link that says that the page was replaced, corrected, contradicted or settled SHALL stay. An item SHALL keep its title, its ref and its marks.

#### Scenario: A page was corrected

- **WHEN** the lines need the room of a lead with four links, and one says that another page corrected it
- **THEN** the lead keeps that link and counts the other three as omitted

#### Scenario: A lead without lines

- **WHEN** the lines need the room of a lead whose own page gave no line
- **THEN** the lead keeps its title, its ref and its marks

### Requirement: A reply that is not cut to size keeps every other field

For REST, the CLI and full detail, `lines` and `more_lines_on_page` SHALL be added to the items, and no other field SHALL change.

#### Scenario: Full detail

- **WHEN** a caller asks for `response_detail="full"` and the reply holds lines
- **THEN** the skills list, the slice, the leads with their descriptions and links, and the agenda are whole

## MODIFIED Requirements

### Requirement: The default connector reply fits the size asked for

The JSON text that the connector returns for a default `activate_context` call SHALL be at most the clamped `max_chars` long. Keys, escapes, the store block and every notice count, also one that the transport adds after the tool returns. This bound comes after each block's own bound. A reply that already fits SHALL be unchanged, byte for byte, unless it owes the saving policy or takes page lines into the room that is left. REST, the CLI and `response_detail="full"` SHALL NOT be cut.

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

### Requirement: What the turn reached outlives what rides on every call

A reply that is too long SHALL drop the skills, the map and the standing preferences, and shorten the saving policy, before the rows, positions and later leads, and those before the rules in force, the choices of an ambiguous message and the pages that it names. A list SHALL shorten from its end, never inside an item, and rows by whole collections. Only page lines MAY take the room of descriptions and links inside an item. Freed room SHALL go back to dropped blocks, the most wanted first.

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

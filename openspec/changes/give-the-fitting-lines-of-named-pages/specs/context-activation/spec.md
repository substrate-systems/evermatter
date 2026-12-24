# Delta for context-activation

## ADDED Requirements

### Requirement: A recall gives fitting lines of the pages that it names

With the setting for page lines on, an activation that names pages SHALL return `page_lines` with lines of the first eight named pages, in the order of the leads, the turn slice and the positions. The strongest lines of all these pages SHALL be taken first. An entry SHALL hold the taken lines of its page in page order, with their headings, and SHALL say when the page holds more. With the setting off, the reply SHALL be byte for byte the reply without this requirement.

#### Scenario: The answer stands further down on a named page

- **WHEN** the request asks for the size of a filter and a named page about the kettle holds that size in its ninth list item
- **THEN** `page_lines` holds that list item whole, with its heading and the page's ref

#### Scenario: No page is named

- **WHEN** the activation names no page
- **THEN** the reply holds no `page_lines`

#### Scenario: The time of the request runs out

- **WHEN** the activation has no time left for the lines
- **THEN** the reply is the one that it gives with the setting off

### Requirement: The rarest words of the request pick the lines

A line SHALL rank by the rarity of the request's words that it or its heading holds. Words of the page's title SHALL NOT count. The block SHALL hold at most 3,000 characters, and the strongest lines SHALL take the room first.

#### Scenario: Every line holds the title's words

- **WHEN** the request names the page's subject and one rarer word that a single line holds
- **THEN** that line ranks above lines that share only the title's words

### Requirement: A line is whole and shows its standing

A line SHALL be a whole list item, paragraph or table row. A longer one than the limit SHALL keep whole sentences around its match and mark what was left out. A line that is replaced, expired, unsure, disputed or due for review SHALL say so in every form of the reply, and a unit whose state could not be proven SHALL say that. A line that is no unit SHALL carry no such mark. A line without room for its marks SHALL be left out.

#### Scenario: A replaced line fits the request

- **WHEN** the best match is a line that a later line on another page replaced
- **THEN** the line carries the mark that it was replaced

#### Scenario: A long paragraph

- **WHEN** the match stands in the middle of a paragraph above the limit
- **THEN** the line holds whole sentences around the match and marks both ends

#### Scenario: An ordinary list item

- **WHEN** a given line is a list item that is no unit
- **THEN** the line carries no mark of its state

#### Scenario: The compact reply

- **WHEN** a client asks for the compact reply and a given line is unsure
- **THEN** the compact reply holds the line with the mark that it is unsure

### Requirement: Page lines respect what the caller may read

The block SHALL be built before the terminal filter, and the filter SHALL decide it again. A page that the caller may not read in full SHALL give no line and no count, and a withheld unit SHALL change nothing in the block.

#### Scenario: A page held back from the caller

- **WHEN** a caller with restricted rights is named a page of which it may read only an excerpt
- **THEN** `page_lines` has no entry for that page and says nothing about it

#### Scenario: Access is withdrawn while the recall runs

- **WHEN** a page's release is withdrawn after its lines were read and before the reply leaves
- **THEN** the reply holds none of its lines

### Requirement: Lines come after the cut and push out no rule, row or limit

The connector's compact reply with lines SHALL be the reply with the setting off with `page_lines` put into it, at most `max_chars` long. `page_lines` SHALL take at most two fifths of `max_chars`. Only the leads, the slice and the agenda SHALL give room. Every other field SHALL be equal in both replies, except `next_action`, the continuity token, and the agenda's own sentences in `user_summary` and `limits`.

#### Scenario: A default reply

- **WHEN** a recall at the default size names six pages and one line on the third answers the request
- **THEN** the reply holds that line whole and is at most `max_chars` long

#### Scenario: Rules in force

- **WHEN** the reply with the setting off holds three rules in force and fills `max_chars`
- **THEN** the reply with lines holds the same three rules with the same text

#### Scenario: No line fits

- **WHEN** not even the strongest line fits by these steps
- **THEN** the reply is the one with the setting off

### Requirement: Leads and then the agenda give room to the lines

Room SHALL come in this order, and only as far as more lines fit by it. A lead or slice item whose page has a line in the reply leaves its list, and its entry carries the lead's links, recording passage and marks. The other leads and slice items lose descriptions and links, and the links are counted as omitted. The agenda shows its counts and is named in `omitted`.

#### Scenario: A page gives lines

- **WHEN** a lead with links and a recording passage has a line in the reply
- **THEN** the page stands in `page_lines` with these links and that passage, and not a second time among the leads

#### Scenario: A lead without lines

- **WHEN** the lines need the room of a lead whose own page gave no line
- **THEN** the lead keeps its title, its ref and its marks, and its links are counted as omitted

#### Scenario: The agenda gives way

- **WHEN** more lines fit only with the agenda as its counts
- **THEN** the agenda shows its counts, `limits` says so, and `omitted` names it

#### Scenario: A new memory with few pages

- **WHEN** a memory holds five pages and no skills, and a named page holds the answer in a list item
- **THEN** the first reply holds that list item

### Requirement: A reply that is not cut keeps every other block

For REST, the CLI and full detail, `page_lines` SHALL be added to the reply and no other block SHALL change.

#### Scenario: Full detail

- **WHEN** a caller asks for `response_detail="full"` and the reply holds lines
- **THEN** the skills list, the slice, the leads and the agenda are whole

### Requirement: The next step points at the lines

The next step SHALL be chosen without regard to the lines. When the final reply holds a line and the chosen step sends the agent to the catalogue, to a lead, to a related page or to a second recall for what was cut, `next_action.state` SHALL be `page_lines` instead. Any other step SHALL stay. The text SHALL let a listed skill that covers the turn go first, say to answer from a line that settles the request, and say to open the page before relying on a part or calling the answer absent.

#### Scenario: Pages and no fitting method

- **WHEN** a reply holds lines, and no method was selected and no read was cut
- **THEN** `next_action.state` is `page_lines`

#### Scenario: A saved method fits

- **WHEN** a reply holds lines and a method was selected for the turn
- **THEN** `next_action.state` is `method_selected`

#### Scenario: A cut reply

- **WHEN** the reply with the setting off says to ask again with more `max_chars`, and lines are put into it
- **THEN** `next_action.state` is `page_lines`, and `limits` still says that the reply was cut

### Requirement: A reply without lines speaks of none

When no line is left after the filter or none fits, the reply SHALL be the one with the setting off, with the same next step, at every door. While the reply holds lines, `user_summary` SHALL NOT say that nothing was found.

#### Scenario: The filter withholds every line

- **WHEN** the terminal filter removes all lines of the block in a REST reply
- **THEN** `next_action.state` is the state that the same reply has with the setting off

### Requirement: The session hook prints page lines

The hook that prints a recall into a session SHALL print the lines of `page_lines` with their page and their marks, at most 1,500 characters beside the room of the other blocks, and SHALL say how many it left out.

#### Scenario: A session that recalls through the hook

- **WHEN** the hook's recall holds lines and one of them was replaced
- **THEN** the printed text holds the lines with their pages, and that line with its mark

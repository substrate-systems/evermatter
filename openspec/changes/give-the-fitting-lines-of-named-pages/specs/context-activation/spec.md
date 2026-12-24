# Delta for context-activation

## ADDED Requirements

### Requirement: A recall gives fitting lines of the pages that it names

With the setting for page lines on, an activation that names pages SHALL return `page_lines` with lines of the first eight named pages, in the order of the leads, the turn slice and the positions. The strongest lines of all these pages SHALL be taken first. An entry SHALL hold the taken lines of its page in page order, with their headings, and SHALL say when the page holds more. With the setting off, the reply SHALL be byte for byte the reply without this requirement.

#### Scenario: The answer stands further down on a named page

- **WHEN** the request asks for the size of a filter and a named page about the kettle holds that size in its ninth list item
- **THEN** `page_lines` holds that list item whole, with its heading and the page's ref

#### Scenario: No page is named

- **WHEN** the activation names no page
- **THEN** the reply holds no `page_lines` and the skills list is whole

#### Scenario: The time of the request runs out

- **WHEN** the activation has no time left for the lines
- **THEN** the reply is the one that it gives with the setting off

### Requirement: The rarest words of the request pick the lines

A line SHALL rank by the rarity of the request's words that it or its heading holds. Words of the page's title SHALL NOT count.

#### Scenario: Every line holds the title's words

- **WHEN** the request names the page's subject and one rarer word that a single line holds
- **THEN** that line ranks above lines that share only the title's words

### Requirement: A line is whole and shows its standing

A line SHALL be a whole list item, paragraph or table row. A longer one than the limit SHALL keep whole sentences around its match and mark what was left out. A line that is replaced, expired, unsure, disputed or due for review SHALL say so in every form of the reply, and one whose state could not be proven SHALL say that. A line without room for its marks SHALL be left out.

#### Scenario: A replaced line fits the request

- **WHEN** the best match is a line that a later line on another page replaced
- **THEN** the line carries the mark that it was replaced

#### Scenario: A long paragraph

- **WHEN** the match stands in the middle of a paragraph above the limit
- **THEN** the line holds whole sentences around the match and marks both ends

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

### Requirement: Page lines make their own room

After the terminal filter, and only when it left a line, the skills list SHALL take its short form and a turn slice item whose page has lines SHALL drop its description. A first reply with `page_lines` SHALL NOT be longer than the same reply with the setting off. A later reply MAY be longer by at most 3,000 characters. When the reply is cut to `max_chars`, the block SHALL yield before the rows, the positions and the leads, its weakest lines first.

#### Scenario: A first reply

- **WHEN** a first recall lists many skills and names six pages
- **THEN** the reply holds lines of those pages and the short skills list, and is no longer than without the lines

#### Scenario: The filter withholds every line

- **WHEN** the terminal filter removes all lines of the block
- **THEN** the reply is the one that it gives with the setting off, the whole skills list included

#### Scenario: A small room for a reply with rows

- **WHEN** a reply with rows and lines is cut to a `max_chars` that holds only one of the two
- **THEN** the rows are the ones that the reply holds with the setting off, and the lines are gone

### Requirement: A conversation gets a line once

A reply SHALL NOT give a line again that the continuity token of the call says was given with the same text and the same marks. The token SHALL record only lines that the reply holds, at most the last 64.

#### Scenario: Two turns on one page

- **WHEN** the second turn of a conversation fits a line that the first reply gave
- **THEN** the second reply does not hold that line and may hold other lines of the page

#### Scenario: The line was replaced in between

- **WHEN** a given line is replaced before the next turn and still fits it
- **THEN** the next reply holds the line with the mark that it was replaced

#### Scenario: The line did not reach the client

- **WHEN** the room of a reply was too small for a line and the next turn fits it again
- **THEN** the next reply may hold that line

### Requirement: The next step points at the lines

When the reply holds `page_lines` and no state above `skill_check` applies, `next_action.state` SHALL be `page_lines`. Its text SHALL name a listed skill that fits the turn first. It SHALL say to answer from a line that settles the request, and to open the page before relying on a part or saying that memory does not hold the answer. `user_summary` SHALL NOT say that nothing was found when the reply holds lines.

#### Scenario: Pages and no fitting method

- **WHEN** a reply holds lines, no listed skill fits, and no method was selected and no read was cut
- **THEN** `next_action.state` is `page_lines` and its text speaks of the lines alone

#### Scenario: A listed skill fits

- **WHEN** a reply holds lines and a listed skill fits the turn
- **THEN** the text of the next step names that skill before the lines

#### Scenario: A saved method fits

- **WHEN** a reply holds lines and a method was selected for the turn
- **THEN** `next_action.state` is `method_selected`

### Requirement: The session hook prints page lines

The hook that prints a recall into a session SHALL print the lines of `page_lines` with their page and their marks, and the same next step as the reply.

#### Scenario: A session that recalls through the hook

- **WHEN** the hook's recall holds lines and one of them was replaced
- **THEN** the printed text holds the lines with their pages, and that line with its mark

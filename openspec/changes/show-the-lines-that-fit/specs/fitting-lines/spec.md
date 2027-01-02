# fitting-lines

## ADDED Requirements

### Requirement: Recall shows the saved lines that fit the message
For a caller with full source access, recall SHALL serve in `fitting_lines` the current typed lines, of any category, that
fit the message best by words and by meaning, from the pages that its turn slice and its task leads hold. Each line SHALL
carry its category, its full text, its page's title, a reference and, where it has one, its date and its recorded verdict.

#### Scenario: A useful line on a page about something broader
- **GIVEN** a long page on suppliers with one line that says how to get clay without a wasted trip
- **WHEN** the message "I need clay" makes that page a lead
- **THEN** `fitting_lines` holds that line with its category, its date and its page

#### Scenario: A line that turned out wrong
- **GIVEN** a line that fits the message and whose recorded verdict is `refuted`
- **WHEN** recall serves it
- **THEN** the line carries that verdict, in the reply and in the hook's text

#### Scenario: A category that the owner made up
- **GIVEN** the same line under a category that no shipped registry knows
- **WHEN** recall answers the same message
- **THEN** the line is served the same way

#### Scenario: A message on a subject with nothing saved
- **GIVEN** a message whose leads came through one shared word, and whose lines score no better than chance
- **WHEN** recall answers
- **THEN** none of those lines is served

#### Scenario: A caller without full source access
- **WHEN** a caller with limited access sends the same message
- **THEN** its reply is the same as without this block

#### Scenario: One shared word in a script without spaces
- **GIVEN** a line without a stored vector, which shares one word with the message, in a script that is indexed in
  overlapping pairs of characters
- **WHEN** recall answers
- **THEN** the pairs of that word count as one shared word, and the line does not qualify by words

### Requirement: The block changes no other block
The block SHALL NOT change which pages are reached or lead, their order, or what any other block holds, where the client
names no size: the size that such a reply holds back for general parts SHALL rise by what the block takes. A line that another block of the reply serves, or that the caller already holds, SHALL NOT be repeated. A
failure of the block SHALL leave the rest of the reply unchanged.

#### Scenario: A rule in force on a named page
- **GIVEN** a message that names a page whose rule `standing_rules` serves
- **WHEN** recall answers
- **THEN** `standing_rules` holds the same rules as without this block, and `fitting_lines` does not repeat them

### Requirement: A line is current or the block says what was not checked
A line that its page marks as replaced, dropped or expired SHALL NOT be served. When the check for a replacement on another
page does not finish, the block SHALL say that it is unchecked and still be served. A line of an unapproved procedure SHALL
say so, and `methods` SHALL stay unchanged.

#### Scenario: A corrected line
- **GIVEN** a page that holds a line and a later line that replaced it
- **WHEN** the page is a lead
- **THEN** only the later line can be served

#### Scenario: The check was cut
- **GIVEN** a recall whose check across pages runs out of time
- **WHEN** a line qualifies
- **THEN** the line is served, and the block says that its replacement was not checked

### Requirement: Showing a line changes no page

A line that the block only shows SHALL NOT cause a write to its page. Its reference SHALL get a durable name when a saved
page cites it, as every other reference does.

#### Scenario: A question leaves the pages alone

- **GIVEN** a line without a durable name on a page that the turn reaches
- **WHEN** the block shows the line
- **THEN** the page keeps its bytes, and the record of the reply still holds the line's reference

### Requirement: The block is small and every page gets its turn
The block SHALL hold at most six lines, within its configured budget, each whole. It SHALL first take at most two lines a
page, and then fill the free slots and room with the next qualified lines in rank order, whatever their page. When more lines
stand on the reached pages than it can rank, it SHALL keep those of the best ranked pages.

#### Scenario: One page with many lines that fit
- **GIVEN** two reached pages, one with five lines that qualify and one with a single line that qualifies
- **WHEN** recall answers
- **THEN** the block holds two lines of the first page, the line of the second page, and then the other lines of the first
  page, as far as they fit

### Requirement: The block states its own gaps
When discovery was cut or the meaning reading did not run for some lines, the block's state SHALL be `partial` with the
reason, never `empty`. Its gaps SHALL NOT change the state of another block.

#### Scenario: A line saved a moment ago
- **GIVEN** a line whose meaning vector is not stored yet, which shares two distinguishing words with the message
- **WHEN** recall answers
- **THEN** the line can be served, the block is `partial`, and the task context keeps its state

#### Scenario: Nothing qualifies
- **GIVEN** a message for which no line on the reached pages qualifies
- **WHEN** recall answers
- **THEN** the block is `empty` and takes no room in a compact reply

### Requirement: The guard and every client form cover the block
The terminal guard SHALL decide every served line again and withhold the block when one is no longer released. The compact
reply and the retrieve hook SHALL show the block's lines. The compact reply SHALL say when the block is `unavailable`. Where
the hook's text is longer than its client accepts, the lines SHALL leave before anything else, the last one first.

#### Scenario: A page withheld while the reply is made
- **GIVEN** a line that qualified, whose page is withheld before the reply leaves
- **WHEN** the guard runs
- **THEN** no line of the block is served, and the other blocks stand

#### Scenario: The lines could not be read
- **WHEN** the step that reads the lines fails or runs out of time
- **THEN** the compact reply holds the block with its state `unavailable` and the reason

#### Scenario: The hook's text is full
- **GIVEN** a prompt whose context fits the client's limit without the lines and not with all of them
- **WHEN** the hook writes its text
- **THEN** it holds everything that it holds without the block, and as many of the first lines as still fit

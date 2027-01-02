## ADDED Requirements

### Requirement: Recall Shows The Lines That Match The Message
A maps reply to a turn that says something SHALL carry a `matching_lines` block when a current line of a reached page shares a word with the turn or its focus. A line is a semantic unit of a compiled page, of any category and kind. The reached pages SHALL be those of the task context, of the turn slice and of the domain profiles that the turn touched, whatever their type. Each item SHALL carry the line's whole text, its reference, its page's title and reference, and its date when it has one.

#### Scenario: A line of another kind answers
- **WHEN** a reached page holds several `[preference]` lines and one `[fact]` line, and the fact shares the most telling words with the message
- **THEN** the block's first item is the fact, whole, with its page

#### Scenario: A profile page that left the line out
- **WHEN** the turn touches a domain whose profile serves only a part of its page, and a line of the rest matches the message
- **THEN** the block shows that line

#### Scenario: No line matches
- **WHEN** no line of a reached page shares a word with the message, and nothing failed
- **THEN** the reply carries no `matching_lines` block, and its other blocks are as they were

#### Scenario: A plain paragraph
- **WHEN** only a paragraph without a category holds the message's words
- **THEN** the block does not show it

### Requirement: The Unit Search Ranks The Lines
The lines SHALL be ordered by the lexical unit search that `search_memory` uses, over the reached pages. The block SHALL NOT add a score, a threshold beyond a match, a word list or a preference for a category. The order of the leads SHALL NOT depend on it.

#### Scenario: A misspelled name
- **WHEN** the message misspells the name of its subject and its other words match a line of a reached page
- **THEN** that line is shown, and no line is shown for the misspelled word

#### Scenario: A long first block
- **WHEN** a page's long first block shares more words with the message than the short line that answers
- **THEN** the short line comes before the block

### Requirement: The Block Repeats No Line And Has Fixed Bounds
The block SHALL leave out a line whose text the reply shows in `positions`, `standing_rules`, the stance or `domain_profiles`. A first page of it SHALL serve at most three lines of one page, six lines in all and 8,000 characters; a next page SHALL have none of these bounds. A line that does not fit SHALL be named in `overflow_refs`, or counted in `omitted`, and SHALL NOT cost a shorter line its place. The block SHALL run within the time cap of the rules in force.

#### Scenario: A position that also matches
- **WHEN** a line is shown as a position and matches the message
- **THEN** it stands in `positions` alone

#### Scenario: Many matching lines
- **WHEN** ten lines of each of three reached pages match
- **THEN** the block serves six lines, at most three of one page

#### Scenario: A line longer than the block
- **WHEN** a matching line is longer than 8,000 characters and another matching line is short
- **THEN** the short line is served whole, and `overflow_refs` names the long one

### Requirement: Only Current Lines Are Shown
The block SHALL admit each line by the lifecycle, replacement and expiry rules of the other unit blocks. A replaced, retired, expired or not yet valid line, and a line of a superseded page, SHALL NOT be shown. A line whose review date has passed SHALL carry that date as `review_due`. When the replacement of a page's lines cannot be proved, that page SHALL give no line and the block SHALL say so.

#### Scenario: A replaced line
- **WHEN** a newer line of the same page, or of another page, supersedes a line that matches the message
- **THEN** the older line is not shown

### Requirement: The Block Follows The Release Rules Of The Other Unit Blocks
A page that the caller may not see SHALL give no line, reference, title or count. For a caller who is served excerpts, the text that this block and the other blocks that quote lines show of a page SHALL together stay within that page's bound. In a vault held by the store, the order of a filtered caller's lines SHALL NOT depend on withheld pages.

#### Scenario: A withheld page
- **WHEN** a page with the best matching line is withheld from the caller
- **THEN** neither the block nor the rest of the reply names the page or its text

#### Scenario: A page already excerpted
- **WHEN** `positions` shows text of a page up to near its excerpt bound, and a further line of it matches
- **THEN** the block counts that line and does not show it

#### Scenario: Withheld pages with the same words
- **WHEN** withheld pages of a store-held vault use the message's words often
- **THEN** a filtered caller gets the same lines in the same order as without those pages

### Requirement: The Terminal Guard Decides The Block Again
The terminal guard SHALL decide every served, named and counted line of the block again. Any failure SHALL make the block `unavailable` with reason `guard` and no items.

#### Scenario: A policy that tightens during the recall
- **WHEN** the caller loses a page, or a counted line, after the block was compiled
- **THEN** the block is `unavailable` with reason `guard`

### Requirement: A Failure Is A State
The block SHALL be `ready` or `partial` when it shows lines, and `unavailable` with its reason when it could not look. One page that cannot be read SHALL NOT cost the lines of the other pages. A fault SHALL NOT change another block or abstain the recall. `limits` SHALL name the block when it could not look.

#### Scenario: Out of time
- **WHEN** the recall has no time left for the block
- **THEN** the block is `unavailable` with reason `budget`, `limits` names the lines that match the message, and the leads are served

#### Scenario: One unreadable page
- **WHEN** one of two reached pages cannot be read
- **THEN** the block shows the lines of the other page with state `partial`

### Requirement: The Lines Outlive The General Lists
When the reply is cut to its size, `matching_lines` SHALL shorten to no fewer than three lines at first, with the other lists, and SHALL be dropped only after the general lists, `records`, `subject_records` and `positions`. It SHALL stand after `positions` and `standing_rules` in the reply. The retrieve hook SHALL show it after them.

#### Scenario: A small size with a long list of skills
- **WHEN** a connector asks for 6,000 characters in a vault with many skills, and the packet does not fit
- **THEN** the skills are cut and the best matching lines stand, each whole

### Requirement: Both Engines Give The Same Lines
For a recall that the read engine serves, `matching_lines` and the summary SHALL equal Python's. When the engine cannot give the same block, it SHALL leave the recall to Python.

#### Scenario: Comparison
- **WHEN** the two engines answer the same message over the same vault
- **THEN** their `matching_lines` blocks are equal, in items, order, references and states

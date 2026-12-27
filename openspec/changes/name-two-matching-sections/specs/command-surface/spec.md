## ADDED Requirements

### Requirement: A section edit never picks between equal headings

An `edit_section` edit SHALL change a section only when the given heading names exactly one. An exact title MUST win over a title that differs only in case or separators, and the level given by `#` marks MUST choose between equal titles. When several sections still match, the server MUST refuse with `AMBIGUOUS_MATCH`, list the matches, say what to send instead, and write nothing.

#### Scenario: Two sections match

- **WHEN** a page has `## Status` and `### Status` and a caller sends the heading `Status`
- **THEN** the edit is refused with `AMBIGUOUS_MATCH`, the refusal lists both headings as written, and the page is unchanged

#### Scenario: The caller gives the level

- **WHEN** the same page gets an edit for the heading `### Status`
- **THEN** only the text below `### Status` changes

### Requirement: A section edit leaves the text around it alone

Text outside the edited section MUST keep its bytes, line endings included, except the `updated` stamp. The server MUST refuse new text that leaves a Markdown block open over the text below it.

#### Scenario: New text leaves a block open

- **WHEN** the new text opens a code fence that it does not close and other text follows it
- **THEN** the edit is refused, the refusal says to close the block, and the page is unchanged

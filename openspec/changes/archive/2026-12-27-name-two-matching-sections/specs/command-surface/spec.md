## ADDED Requirements

### Requirement: A section edit never picks between equal headings

An `edit_section` edit SHALL change a section only when the given heading names exactly one. An exact title MUST win over a title that differs only in case or separators, and the level given by `#` marks MUST choose between equal titles. When several sections still match, the server MUST refuse with `AMBIGUOUS_MATCH`, list the matches, say what to send instead, and write nothing. An accepted relation is not such an edit: it SHALL go to the first section that the relation reader reads.

#### Scenario: Two sections match

- **WHEN** a page has `## Status` and `### Status` and a caller sends the heading `Status`
- **THEN** the edit is refused with `AMBIGUOUS_MATCH`, the refusal lists each heading with its level and title, and the page is unchanged

#### Scenario: The caller gives the level

- **WHEN** the same page gets an edit for the heading `### Status`
- **THEN** only the text below `### Status` changes

### Requirement: A section edit leaves the text around it alone

The change of a section MUST keep the bytes of the body outside it, line endings included. Only a section that is added at the end of the page replaces the blank lines that ended the page. New text MUST NOT take in or change a Markdown block of the text below it: the server MUST add a blank line where that keeps them apart, and MUST refuse the text otherwise. Two lists that meet MAY become one list.

#### Scenario: New text leaves a block open

- **WHEN** the new text opens a code fence that it does not close and other text follows it
- **THEN** the edit is refused, the refusal says to close the block, and the page is unchanged

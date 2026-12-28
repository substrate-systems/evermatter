## ADDED Requirements

### Requirement: Search preview trims preserve matching words

For an unrestricted owner, a search preview SHALL serve a link trim only when it preserves every literal and stem match in the plain window, contains a Unicode letter or number, and leaves no half of a recognised link. Otherwise it SHALL serve the plain preview byte for byte. Python and the read engine SHALL use the same rule.

#### Scenario: A link target supplies a second match

- **WHEN** a plain preview contains two query matches and trimming a cut link target removes one
- **THEN** the preview returns the original plain bytes

#### Scenario: A trim leaves only punctuation or marks

- **WHEN** removing a cut link would leave no letter or number
- **THEN** the preview returns the original plain bytes

#### Scenario: A readable trim preserves the matches

- **WHEN** trimming leaves readable text with every match and leaves no recognised link in pieces
- **THEN** the preview serves the trim

#### Scenario: A preview folds whitespace

- **WHEN** a row or compact preview collapses a gap across lines
- **THEN** link recognition uses the original line breaks

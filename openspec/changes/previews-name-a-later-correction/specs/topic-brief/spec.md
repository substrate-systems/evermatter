## ADDED Requirements

### Requirement: A note's line names a later correction

The line that a brief shows for a note is its authored `summary` or `question`. Where the note holds a unit that another unit of the same note replaces, that line SHALL carry the notice or the count that the context-activation requirements "The notice of a correction" and "Words that state no replaced text" describe. The notice SHALL be at most 240 characters long.

#### Scenario: The summary is older than the correction
- **WHEN** a note's `summary` states a claim that a later observation of the note replaces
- **THEN** the note's line in the brief also states the text that holds now

## ADDED Requirements

### Requirement: A message about many files leads to all of them

A message of a series that concerns more files than it names SHALL give the first of them and the number left, and SHALL name a file beside the series record that lists all of them, one per line, readable by its owner only. When that file cannot be written, the message SHALL say so and SHALL still be given.

#### Scenario: Seventy files are too large

- **WHEN** a series stops because 70 files are above the cell's file limit
- **THEN** the message names the first 50, says that 20 more exist, and names the file that lists all 70

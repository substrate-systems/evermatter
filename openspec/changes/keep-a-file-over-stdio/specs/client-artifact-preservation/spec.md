## ADDED Requirements

### Requirement: save_evidence over stdio keeps a file in the same steps

`save_evidence` with `upload` over stdio SHALL follow the stdio requirements of `save_source` for the copy line, the second call, its callers and its limits. The second call SHALL preserve the exact bytes as Evidence under all of its own arguments, including its protection and sensitivity.

#### Scenario: An agent preserves a photo over stdio

- **WHEN** an agent sends `save_evidence` with `upload` for a photo, runs the line and sends the same call again
- **THEN** the named scope and category hold the photo's exact bytes

#### Scenario: A protected original

- **WHEN** the second call asks for raw protection
- **THEN** the stored original is protected

## ADDED Requirements

### Requirement: A Cloud job rests on its stored login between requests

A Cloud gateway proves a login only inside a live request. Before each batch and at commit, a Cloud import job SHALL therefore check that the serving cell is the cell that accepted it, with the source release, the target authority and the deadline. A start and each continuation SHALL need a live login. Any other check that needs a live login SHALL NOT accept the stored one. A batch or a restart SHALL NOT move the deadline.

#### Scenario: An import finishes after its request ends

- **WHEN** an app starts an import on a Cloud cell and its request ends
- **THEN** the batches run and the job completes inside its window, and another connected app of the same owner reads the same status

#### Scenario: A job in another cell gains nothing

- **WHEN** a stored job is served by a cell other than the one that accepted it
- **THEN** its next batch commits no row and the job pauses with `authority_lost`

#### Scenario: A continuation needs a live login

- **WHEN** a paused Cloud job is continued without a login that the gateway proves for that request
- **THEN** the continuation refuses, and the deadline does not move

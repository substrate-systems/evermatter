# attention-queue Delta

## ADDED Requirements

### Requirement: A start reply takes its due list from the last finished build

A bootstrap reply under a request budget SHALL take the due list from the last build that the background finished for the requesting audience. It SHALL NOT build the list itself. A missing list, a list that a later change may have outdated, and a read that the budget cut SHALL each leave a request for a background build. Requests that wait for the same audience SHALL become one build.

When a change after the build may be missing from the list, the due block SHALL carry `as_of`, the time of the build. An item that the current projection or review state no longer holds as due SHALL be left out at once.

A list SHALL NOT be served once any release answer that it was built under is different for the caller. No finished list SHALL be reported as `being_built`, distinct from an empty list and from a failed read.

The last finished list of an audience with whole-vault authority SHALL survive a restart of the service.

#### Scenario: A page became due after the build

- **WHEN** a second item becomes due after the last finished build and a conversation starts
- **THEN** the reply carries the first item and `as_of`, and a build is requested
- **AND** a reply after that build carries both items without `as_of`

#### Scenario: The service restarts

- **WHEN** a conversation starts after a restart, before any build of this process has finished
- **THEN** the reply carries the list of the last process with `as_of`

#### Scenario: A page is withheld after the build

- **WHEN** the caller may no longer see a page that the list was built with
- **THEN** the reply carries no item and no count of that list, and reports that the list is being built

#### Scenario: No build has finished yet

- **WHEN** a conversation starts and no build has finished within the time of the read
- **THEN** the reply reports the due list as `being_built`, and names no truncated stage for it

#### Scenario: Several reads are cut

- **WHEN** three start replies in a row run out of time for the list while a build is requested or runs for the same state
- **THEN** one build runs for them

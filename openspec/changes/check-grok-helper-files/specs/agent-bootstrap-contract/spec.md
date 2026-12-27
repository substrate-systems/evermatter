## ADDED Requirements

### Requirement: Grok Build checks for helper files

At `balanced` and `maximal`, the Grok Build capture hook SHALL check for local
files named by finished helpers on normal root Stops. It SHALL require a
creation time within the session and exclude temporary files, hidden paths
and git working trees. It SHALL use only the local session records and file
metadata or digests, within the file check's time limit. Its reminder SHALL
give only names and the private list path, and SHALL leave the judgement of
what to keep to the agent.

#### Scenario: A finished helper names an unsaved report

- **WHEN** a finished helper names a new report and the session has no proof of its storage
- **THEN** the hook asks about the report in Stop feedback, at most twice

#### Scenario: A receipt proves storage

- **WHEN** the root or a helper records a matching storage receipt
- **THEN** the file check leaves that report out

#### Scenario: A finished row cannot be read

- **WHEN** a log holds a finished row that is above the size limit or is no JSON
- **THEN** the check passes over that row and reads the rows after it

#### Scenario: The Stop is already continuing the turn

- **WHEN** the Stop marks a continuation of a held turn
- **THEN** the file check reads available proofs without sending a reminder

#### Scenario: The proof scan cannot finish

- **WHEN** a transcript is incomplete, a helper is still running, or the proof scan runs out of time
- **THEN** the file check stays quiet and retains progress through complete rows

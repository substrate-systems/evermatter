## ADDED Requirements

### Requirement: Codex checks for helper files

At a root Codex CLI Stop at `balanced` or `maximal`, the capture hook SHALL
name each file that a finished helper's final text names and that no readable
local rollout proves saved. It SHALL leave out a file that was sent when no
rollout shows the answer, and temporary, hidden and Git working-tree files. A
file SHALL have a known creation time after the root session's start. The hook
SHALL use the bounded file reminder, with no network request and no file
contents.

#### Scenario: Two helpers complete and one report is kept

- **WHEN** two helpers in the session finish and each names a new report
- **AND** a recorded tool result proves one report was kept
- **THEN** the reminder names the unproven report
- **AND** it excludes the kept report

#### Scenario: A save runs inside a cell

- **WHEN** code in an `exec` cell saves a file, and a row of the log shows its receipt
- **THEN** the reminder excludes the file

#### Scenario: The log cannot tell whether a save worked

- **WHEN** the log shows that a file was sent and not what the server answered
- **THEN** no reminder names the file until it changes

#### Scenario: A helper is forked from its parent

- **WHEN** a helper's log starts with rows that it inherits from its parent
- **THEN** a file that only those rows name is not treated as the helper's report

#### Scenario: A script runs the session

- **WHEN** the root session's first row gives `exec` as its source
- **THEN** the file check holds no turn and sends no reminder

#### Scenario: A Stop is already continuing

- **WHEN** Codex runs the Stop with `stop_hook_active` set
- **THEN** the file check can record new proof and sends no reminder

#### Scenario: A rollout is incomplete

- **WHEN** a local rollout ends in a partial row or the look ends before all selected rollouts are read
- **THEN** the check sends no reminder and can continue at a later Stop

#### Scenario: A finished row cannot be read

- **WHEN** a finished row is above the size limit, is no JSON or has a shape that the check does not know
- **THEN** the check passes over it and reads the rows after it

#### Scenario: A log is abandoned

- **WHEN** nobody has written for ten minutes to a log whose first row, last row or helper's turn is unfinished
- **THEN** the check stops waiting for that log and names the files of the other reports

#### Scenario: The check gives something up

- **WHEN** a Stop's check passes over a row or a log, or ends on a fault
- **THEN** the hook's log gains one row with the kinds and counts, and no name of a file or a folder

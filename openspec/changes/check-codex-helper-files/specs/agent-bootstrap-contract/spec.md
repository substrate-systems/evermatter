## ADDED Requirements

### Requirement: Codex checks for helper files

At a root Codex CLI Stop at `balanced` or `maximal`, the capture hook SHALL
check readable local rollouts for files named in a finished helper's final
text and missing proof of a save. It SHALL use known creation times after
the start of the root session and exclude temporary, hidden and Git
working-tree files. The check SHALL use the existing bounded file reminder
and shall make no network request or include file contents in the reminder.

#### Scenario: Two helpers complete and one report is kept

- **WHEN** two helpers in the session finish and each names a new report
- **AND** a recorded tool result proves one report was kept
- **THEN** the reminder names the unproven report
- **AND** it excludes the kept report

#### Scenario: A Stop is already continuing

- **WHEN** Codex runs the Stop with `stop_hook_active` set
- **THEN** the file check can record new proof and sends no reminder

#### Scenario: A rollout is incomplete

- **WHEN** a local rollout ends in a partial row or the look ends before all selected rollouts are read
- **THEN** the check sends no reminder and can continue at a later Stop

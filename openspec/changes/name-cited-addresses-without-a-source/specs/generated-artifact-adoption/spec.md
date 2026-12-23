## ADDED Requirements

### Requirement: The skill says that a helper's report is kept

The skill's engagement reference SHALL say that a report which a helper agent or a workflow run hands to the active agent, and that the work rests on, is kept like a file that is handed to the user. It SHALL limit the exception for the user's workspace to files inside a git working tree and to edits of the user's own files.

#### Scenario: A client without the file check

- **WHEN** an agent on a client without the Stop hook reads the engagement reference after a helper wrote a report into a plain folder of the user's workspace
- **THEN** the reference tells it to keep that report, and not that the workspace needs no adoption

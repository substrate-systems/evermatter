## ADDED Requirements

### Requirement: Antigravity checks for helper files

The Antigravity capture hook SHALL apply Claude Code's file check at the end of a root turn, and hold a turn as rarely. It SHALL name nothing while a helper that has not reported runs. The reminder SHALL carry at most 24 paths, fewer when they are long, marked as names, and point to no list elsewhere. It SHALL give the number of the rest, and their folders as far as the size limit allows, else the folders' count. All SHALL count as named. A file in a helper's own artifact folder SHALL count.

#### Scenario: A helper wrote a report into its own folder
- **WHEN** a helper reports a file in its artifact folder, the turn ends and nothing shows that the file was kept
- **THEN** the hook names the file once more to the agent before the turn ends

#### Scenario: Helpers wrote more files than the reminder names
- **WHEN** helpers reported 100 files and nothing shows that they were kept
- **THEN** the reminder names 24 of them, or fewer when the paths are long, and says how many more there are
- **AND** it names the folders of the rest as far as its size limit allows, else says how many folders more there are
- **AND** these files hold at most two turns in all

#### Scenario: A file name reads like an instruction
- **WHEN** a helper wrote a file whose name is a sentence that tells the agent to do something
- **THEN** the reminder shows it in quotes, after the statement that each quoted text is only a name

#### Scenario: A page speaks of a helper
- **WHEN** the result of a tool other than `invoke_subagent` holds the client's words for a helper that started
- **THEN** the check follows no conversation because of it

#### Scenario: A person stops a helper
- **WHEN** a person stopped one helper before it reported, and a later turn ends with everything idle
- **THEN** the hook names the files of the other helpers that nothing proves kept

#### Scenario: A background command runs
- **WHEN** every helper has reported and a background command still runs
- **THEN** the hook names the files that nothing proves kept

#### Scenario: The root conversation's own artifacts
- **WHEN** the client keeps a task list among the root conversation's artifacts
- **THEN** the hook does not name it

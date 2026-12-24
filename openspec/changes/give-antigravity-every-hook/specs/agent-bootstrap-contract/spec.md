## ADDED Requirements

### Requirement: Antigravity checks for helper files

In Antigravity, the capture hook SHALL apply the file check of Claude Code at the end of a turn of the root conversation, under the same limits. It SHALL name nothing while a helper runs that has not reported. A file directly in a helper's own artifact folder SHALL count as a file that the work produced.

#### Scenario: A helper wrote a report into its own folder
- **WHEN** a helper reports a file in its artifact folder, the turn ends and nothing shows that the file was kept
- **THEN** the hook names the file once more to the agent before the turn ends

#### Scenario: A person stops a helper
- **WHEN** a person stopped one helper before it reported, and a later turn ends with everything idle
- **THEN** the hook names the files of the other helpers that nothing proves kept

#### Scenario: A background command runs
- **WHEN** every helper has reported and a background command still runs
- **THEN** the hook names the files that nothing proves kept

#### Scenario: The root conversation's own artifacts
- **WHEN** the client keeps a task list among the root conversation's artifacts
- **THEN** the hook does not name it

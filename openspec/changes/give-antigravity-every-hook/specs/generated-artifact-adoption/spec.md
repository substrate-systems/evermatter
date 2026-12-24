## ADDED Requirements

### Requirement: Antigravity checks for helper files

When a turn ends in Antigravity and no helper runs, the capture hook SHALL name the files that reports name, that the work produced and that nothing proves kept, under the limits that hold in Claude Code. While a helper runs it SHALL name none.

#### Scenario: A helper wrote a report
- **WHEN** a helper's last message names a report outside a git working tree, the turn ends and nothing shows that the report was kept
- **THEN** the hook names the report once more to the agent before the turn ends

#### Scenario: A helper's log cannot be read
- **WHEN** the full log of a helper is missing
- **THEN** the hook uses the helper's last message from the parent's log and counts no file as kept because of that helper

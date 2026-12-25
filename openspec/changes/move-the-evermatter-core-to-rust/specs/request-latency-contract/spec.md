## ADDED Requirements

### Requirement: Every public command has one latency class

The latency contract SHALL place every public command in exactly one of two rows, without a wildcard. `programme-public-warm` SHALL list the commands whose installed warm p95 must stay below one second, and the tool names that the read-only canary calls. `ancillary-public-observed` SHALL list the commands that are measured without a threshold. `ordinary-write-warm` SHALL list only sub-second commands. No other registry or document SHALL hold a command's class.

#### Scenario: A new command arrives without a class

- **WHEN** a pull request adds a public command and leaves both rows unchanged
- **THEN** the contract test fails and names the command

#### Scenario: An ancillary command is slow

- **WHEN** an ancillary command takes longer than one second on the installed service
- **THEN** the report shows its measured percentiles
- **AND** it emits no latency failure

#### Scenario: A sub-second command is slow

- **WHEN** a sub-second command's warm p95 is one second or more over a window with enough samples
- **THEN** the report shows a failure for that command

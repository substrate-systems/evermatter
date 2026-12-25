# memory-reporting Specification

## Purpose

Let the owner choose how much technical detail an assistant includes when it reports what Evermatter did.

## Requirements

### Requirement: The owner chooses how the assistant reports memory activity

`memory_settings` SHALL show the active reporting detail and allow the owner to set it or reset it. The default SHALL be plain language. The setting SHALL apply across contexts for the verified owner of the served vault. An unreadable value SHALL fall back to plain reporting and remain visible as unreadable in the settings view.

#### Scenario: An owner selects technical reporting

- **WHEN** the owner selects technical reporting in a coding client and then opens settings in a chat client bound to the same vault and identity
- **THEN** the chat client shows technical reporting as active

#### Scenario: A person resets reporting detail

- **WHEN** the owner resets the setting in one client and an existing chat bound to the same vault reports a direct save on the same subject
- **THEN** settings show the plain default and the save result tells the existing chat to use plain reporting without requiring a new recall

#### Scenario: Another identity reads the setting

- **WHEN** a caller uses a different verified identity on a shared service
- **THEN** the caller does not receive or change the owner's reporting preference

### Requirement: An outcome carries the current reporting guidance

An Evermatter result that the assistant uses to report an outcome SHALL include the current reporting guidance for the verified caller. This includes direct saves, refusals, and pending results in hooked and MCP-only clients. The complete result SHALL stay within its existing wire limit.

#### Scenario: An MCP client requests minimum context

- **WHEN** a client asks for a compact response with the minimum recall budget and reports an Evermatter outcome
- **THEN** the result still carries the current reporting guidance

#### Scenario: A Records result fills its available space

- **WHEN** a caller receives a Records page or row fragment at its size limit
- **THEN** the complete MCP response includes the reporting guidance within the same wire limit

### Requirement: Reporting detail preserves every material outcome

Involvement SHALL continue to decide when to mention routine memory activity. Both reporting levels SHALL disclose an unsuccessful, uncertain, or unfinished save and its available next step at every involvement level.

#### Scenario: A pending save is reported at both levels

- **WHEN** a save still awaits confirmation
- **THEN** the assistant says that the save is pending and gives the available next step in either mode
- **AND** when the result exposes a relevant public diagnostic, technical reporting includes one such detail and plain reporting omits the technical label

#### Scenario: The person requests details for one reply

- **WHEN** the person asks what a specific failure means while the active setting is plain
- **THEN** the assistant explains the available detail for that reply and leaves the preference as it was

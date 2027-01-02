## ADDED Requirements

### Requirement: The upload block is a topic of the instructions

`read_instructions` SHALL answer the topic `upload-block`, and the topic `send a file`, in either case and with spaces or hyphens. The answer SHALL say that the block is part of the packaged skill, and SHALL name each way to keep a file without it, in the order to try them. On Evermatter Cloud it SHALL hold the person's Home link in `home_url`. It SHALL hold no command.

#### Scenario: An app without the skill asks for the block

- **WHEN** an app on Evermatter Cloud calls `read_instructions` with the topic `upload block`
- **THEN** the answer names the file handle, the text in the call, and the Home link
- **AND** the call is not refused

#### Scenario: Another unknown topic

- **WHEN** an app asks for a topic that names no tool, no operation and no other topic that this server describes, such as the upload block
- **THEN** the call is refused with `INVALID_OPERATION` as before

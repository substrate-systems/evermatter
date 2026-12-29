## ADDED Requirements

### Requirement: The packages for OpenAI's apps name only their own tools

The build SHALL rewrite the skills of the package for OpenAI's directory and of the Codex package with hooks, so that no text names a door or an operation outside the short list. The texts of that package's hooks SHALL follow the same rule, and its capture hook SHALL count a save made with a tool of the short list. The build SHALL fail when one is left.

#### Scenario: A skill gains a call to a door

- **WHEN** a shared skill gains a call that the short list does not hold, and the build has no rewrite for it
- **THEN** the build of that package fails and names the file and the call

#### Scenario: The capture hook runs in Codex on Cloud

- **WHEN** a person saves a new entity with `create_entity` and the turn ends
- **THEN** the hook counts the save, and asks for no tool that the list does not hold

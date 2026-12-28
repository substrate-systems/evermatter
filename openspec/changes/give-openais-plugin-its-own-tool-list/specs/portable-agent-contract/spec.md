## ADDED Requirements

### Requirement: The package for OpenAI's directory names only its own tools

The build SHALL rewrite the skills of the package for OpenAI's directory so that no text names a door or an operation outside the short list. The build SHALL fail when one is left.

#### Scenario: A skill gains a call to a door

- **WHEN** a shared skill gains a call that the short list does not hold, and the build has no rewrite for it
- **THEN** the build of that package fails and names the file and the call

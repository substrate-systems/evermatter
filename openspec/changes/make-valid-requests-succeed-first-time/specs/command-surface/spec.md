## ADDED Requirements

### Requirement: A hook's recall names the tools of the agent that reads it

A recall that Evermatter's own hook sends over REST or the CLI SHALL name public MCP tools with their arguments in each call that the reply proposes, because the hook puts the reply before an agent that holds those tools. This is the one exception to the rule that REST and CLI keep the grouped spelling. The service SHALL recognise such a recall by the app's name together with the episode key and the folder key that the hook derives, never by the app's name alone.

#### Scenario: A hook sends a recall
- **WHEN** the retrieve hook sends a recall over REST or the CLI with its app's name, its episode key and its folder key
- **THEN** each call that the reply names is a public MCP tool with that tool's arguments

#### Scenario: Another caller names its app
- **WHEN** a REST or CLI caller sends a recall with its app's name and without both keys of a hook
- **THEN** each call that the reply names uses the grouped spelling, which that door takes

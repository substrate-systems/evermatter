## ADDED Requirements

### Requirement: An approval refusal for a skill page names how to switch a skill off

When an approval action refuses a `ref` whose last path segment is the Agent Skills file name `SKILL.md`, with or without `.md`, the refusal SHALL say that approval does not switch a skill off. It SHALL name the two routes that do: setting a status whose registry class is not `live` on the skill page, and `pack.disable` for a skill that a pack installed. The check SHALL test the file name only and SHALL read nothing.

#### Scenario: An agent tries to revoke a skill to turn it off
- **WHEN** an agent calls `revoke` with the path of a vault skill page
- **THEN** the call is refused, writes nothing, and the remediation names the status route and `pack.disable`

#### Scenario: Other refusals are unchanged
- **WHEN** an agent calls `revoke` with a ref that is neither a stable memory ref nor a `SKILL.md` path
- **THEN** the refusal and its remediation are the ones the action gives today

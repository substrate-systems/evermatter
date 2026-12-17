## ADDED Requirements

### Requirement: The profiles block asks for a missing goal line

The profiles block's framing text SHALL ask the agent, when the person states or defends a lasting goal for a served domain that no served line holds, to preview that goal as a line of the domain's profile and ask the person to confirm its exact words before saving.
A domain whose capture value is off SHALL get no such request.

#### Scenario: A goal stated in chat is offered as a line
- **WHEN** the served `atlas` profile holds no line about offline use, and the person says that Atlas must always work offline
- **THEN** the agent previews an `atlas` profile line for it and asks the person to confirm its words in that turn

#### Scenario: A domain with capture off is not offered
- **WHEN** the person's capture value for `atlas` is off
- **THEN** the framing text for `atlas` asks for no preview

### Requirement: The episode recap reports stated goals

An episode `record` SHALL accept `goals`, at most 8 entries of `{text, domain, line}`, where `line` is the ref of a served line of that domain's profile or null, and SHALL reject any other shape with an error that names the field.
Each goal with a null `line` in a domain whose capture value is not off SHALL become one review item that carries a profile preview for the owner to confirm or dismiss.

#### Scenario: An unheld goal becomes a review item
- **WHEN** an episode records `goals` [{text: "Atlas always works offline", domain: atlas, line: null}]
- **THEN** one review item carries an `atlas` profile preview with that text, and the profile is unchanged until the owner confirms it

#### Scenario: A held goal creates nothing
- **WHEN** an episode records a goal whose `line` names a served `atlas` profile line
- **THEN** no review item is created

#### Scenario: A line from another domain is refused
- **WHEN** a goal's `line` names a line of a different domain's profile
- **THEN** the record fails with an error that names `goals`

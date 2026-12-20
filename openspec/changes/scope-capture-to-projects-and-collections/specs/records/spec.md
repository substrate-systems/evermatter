## ADDED Requirements

### Requirement: An automatic create may declare its collection's subject
`records.create` with `automatic: true`, and `add_record` with `new_collection`, MAY declare `topics` and `project` or `projects` beside the minimal manifest's keys. The server SHALL check each topic against the vocabulary topics registry and each project key against the project registry, when it validates the call and again when the create commits. It SHALL refuse an unknown key, naming the closest keys.

#### Scenario: A declared topic and project are written
- **WHEN** an agent creates a collection automatically that declares the topic `health` and the project `client-x`, both registered
- **THEN** the manifest carries both declarations, and every other automatic bound still applies

#### Scenario: An unknown topic is refused
- **WHEN** an automatic create declares a topic that the vocabulary topics registry does not hold
- **THEN** the server creates nothing and the refusal names the closest topics

#### Scenario: A topic removed before commit
- **WHEN** a declared topic is valid when the call is checked but is removed from the registry before the create commits
- **THEN** the commit refuses the create and creates nothing

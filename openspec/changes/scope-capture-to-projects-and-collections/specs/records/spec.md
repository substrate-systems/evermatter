## ADDED Requirements

### Requirement: An automatic create may declare its collection's subject
`records.create` with `automatic: true`, `add_record` with `new_collection`, and an import preview without a collection MAY declare `topics` and `project` or `projects` beside the minimal manifest's keys. A topic is a domain key. The server SHALL resolve each topic through the domain taxonomy and each project key through the project registry, when it validates the call and again when the create commits. It SHALL refuse a miss, naming the closest keys.

#### Scenario: A declared topic and project are written
- **WHEN** an agent creates a collection automatically that declares the topic `health` and the project `client-x`, both registered
- **THEN** the manifest carries both declarations, and every other automatic bound still applies

#### Scenario: An unknown topic is refused
- **WHEN** an automatic create declares a topic that resolves to no domain key
- **THEN** the server creates nothing, and the refusal names the closest domain keys and the domains registry as the way to add one

#### Scenario: A topic removed before commit
- **WHEN** a declared topic is valid when the call is checked but is removed from the registry before the create commits
- **THEN** the commit refuses the create and creates nothing

#### Scenario: An import preview drafts a declared subject
- **WHEN** an import preview without a collection declares the topic `health`, `health` carries advisory, and the vault-wide value is silent
- **THEN** the drafted manifest carries the topic `health`, and the drafted create is not marked automatic and tells the agent to ask first

### Requirement: A manifest revise declares only registered subjects
Every manifest revise SHALL check at commit each `topics`, `project` or `projects` value that it adds or changes. It SHALL refuse a topic that resolves to no domain key, or a project key that the project registry does not hold. The refusal SHALL name the closest keys and the route that registers one. A declaration the manifest already held SHALL be kept and named in a finding.

#### Scenario: A revise that adds an unknown project
- **WHEN** a revise of a collection's manifest adds `project: client-y`, which the project registry does not hold
- **THEN** the revise is refused, nothing changes, and the refusal names the closest keys and how to register `client-y`

#### Scenario: A revise that keeps an old unknown topic
- **WHEN** a manifest already declares a topic that resolves to no domain key, and a revise changes only its description
- **THEN** the revise commits and a finding names the unresolved topic

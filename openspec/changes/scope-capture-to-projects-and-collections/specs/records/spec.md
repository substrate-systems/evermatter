## ADDED Requirements

### Requirement: An automatic create may declare its collection's subject
`records.create` with `automatic: true`, `add_record` with `new_collection`, and an import preview without a collection MAY declare `topics` and `project` or `projects` beside the minimal manifest's keys. The import preview SHALL render them into the drafted manifest. The server SHALL decide an automatic create under the value that its declarations give by the page rule.

#### Scenario: A declared topic and project are written
- **WHEN** an agent creates a collection automatically that declares the topic `health` and the project `client-x`, both registered
- **THEN** the manifest carries both declarations, and every other automatic bound still applies

#### Scenario: An import preview drafts a declared subject
- **WHEN** an import preview without a collection declares the topic `health`, `health` carries advisory, and the vault-wide value is silent
- **THEN** the drafted manifest carries the topic `health`, and the drafted create is not marked automatic and tells the agent to ask first

### Requirement: Every collection write declares only registered subjects
Every route that creates or revises a collection manifest SHALL check each `topics`, `project` or `projects` value that it adds or changes, when it validates the call and again at commit. This covers a confirmed create, an automatic create and an import preview. The check SHALL refuse a topic that resolves to no domain key through the taxonomy, and a project key that the project registry does not hold. A declaration the manifest already held SHALL be kept and named in a finding.

#### Scenario: A confirmed create with an unknown topic
- **WHEN** the owner confirms a collection create whose manifest declares a topic that resolves to no domain key
- **THEN** both the validate action and the create refuse it, and nothing is created

#### Scenario: A topic removed before commit
- **WHEN** a declared topic is valid when the call is validated but is removed from the domain registry before the create commits
- **THEN** the commit refuses the create and creates nothing

#### Scenario: A revise that adds an unknown project
- **WHEN** a revise of a collection's manifest adds `project: client-y`, which the project registry does not hold
- **THEN** the revise is refused, nothing changes, and the refusal says how to register `client-y`

#### Scenario: A revise that keeps an old unknown topic
- **WHEN** a manifest already declares a topic that resolves to no domain key, and a revise changes only its description
- **THEN** the revise commits and a finding names the unresolved topic

### Requirement: A declaration refusal names only keys its caller may read
A refusal of a declared topic or project key SHALL name the route that registers one: the domains registry for a topic, `register_project_key` for a project. It SHALL name the closest keys only from a registry that the caller's view admits. A caller whose view does not admit that registry SHALL get the route and no key.

#### Scenario: An unrestricted caller gets the closest keys
- **WHEN** the owner's agent declares the topic `helth` on a create
- **THEN** the refusal names the closest domain keys, such as `health`, and the domains registry as the way to add one

#### Scenario: A restricted caller gets only the route
- **WHEN** a caller whose view does not admit the domain registry declares a topic that resolves to no domain key
- **THEN** the refusal names the domains registry as the way to add one, and names no domain key

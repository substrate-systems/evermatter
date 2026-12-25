## ADDED Requirements

### Requirement: A typed creation with an entity type names the entity create

When a typed creation or its preview names an unregistered note type that the entity-type registry resolves, and that is no line category, the refusal SHALL name the operation that creates an entity page and its required arguments, with the resolved entity type. The entity types SHALL come from the registry that the caller may read.

#### Scenario: A note of type person

- **WHEN** an agent calls or previews `create_note` with `type: People`
- **THEN** the refusal names `connections.create_entity` with `entity_type` `person`, `name` and `summary`, and writes nothing

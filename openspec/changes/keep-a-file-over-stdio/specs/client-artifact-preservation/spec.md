## ADDED Requirements

### Requirement: save_evidence over stdio answers with the local line

When a proven stdio request of the owner calls `save_evidence` with `upload`, the reply SHALL carry the same local line as `save_source` does, bound to the Evidence save's scope, category and description. Running it SHALL preserve the exact bytes as Evidence.

#### Scenario: An agent preserves a photo over stdio

- **WHEN** an agent calls `save_evidence` with `upload` for a photo over stdio and runs the line
- **THEN** the named scope and category hold the photo's exact bytes

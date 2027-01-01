## MODIFIED Requirements

### Requirement: Exact-byte guidance states client capabilities

Tool guidance SHALL direct agents to original handles or upload handoffs for material they did not author.
The CLI SHALL refuse traversal, symlinks and special files outside its selected read root.
The service SHALL receive bytes rather than a caller-selected server path.
A caller that no upload can serve, and Cloud without a gateway bridge, SHALL report that limitation explicitly.

#### Scenario: A file path escapes the selected root

- **WHEN** the CLI receives a traversal path or symlink through handoff mode
- **THEN** it refuses before sending bytes
- **AND** no server path is opened on the caller's behalf

## ADDED Requirements

### Requirement: The audit counts Sources whose kind nobody chose

The audit SHALL register a `source_kind_missing` category. It SHALL report at most one finding, which names the newest Source without a chosen kind, the total number and the number saved in the last 7 days. The category's count SHALL be the total. It SHALL count only Sources that the audience may read, and SHALL leave out a Source that a correction replaced. The category SHALL NOT join the default attention union.

#### Scenario: A backlog and a new arrival are told apart

- **WHEN** one Source without a kind is old, one was saved this week, and another has a kind
- **THEN** the audit reports one finding with a total of two and one recent Source
- **AND** the finding names the Source saved this week

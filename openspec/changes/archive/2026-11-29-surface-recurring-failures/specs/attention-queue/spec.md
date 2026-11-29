## ADDED Requirements

### Requirement: Recurring outcomes is a default family

The audit SHALL register a `recurring_outcomes` category whose findings come only from collections with a valid `recurrence` binding. The category SHALL be in the default attention union, the due-state projection categories and the delta categories, and therefore a registered family for dispositions, ranked with the severity of a review candidate. A vault with no binding SHALL produce no finding.

#### Scenario: A recurring group reaches the due-state block

- **WHEN** a bound collection gains a finding and the agent's next write commits
- **THEN** the compact response's `due_state` block counts the `recurring_outcomes` category and names the finding's reference

#### Scenario: A quiet disposition

- **WHEN** the family's disposition is `quiet`
- **THEN** the audit still measures it, and it leaves the default union, the carriers and the write advisories as any other quiet family does

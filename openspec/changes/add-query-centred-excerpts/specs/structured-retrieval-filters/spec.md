## ADDED Requirements

### Requirement: Search accepts date bounds in filters

Page, unit and passage search SHALL accept `updated_after`, `updated_before` and `recency_days` at the top level of `filters`.
Each surface SHALL use its existing date validation, comparisons and uncertainty reporting.
A supplied bound SHALL have a value. A bound in both locations SHALL count once if the values and types match.
Search SHALL refuse conflicting values before it retrieves candidates.

#### Scenario: A date bound and another filter apply together

- **WHEN** a caller supplies `updated_after` and a page status in `filters`
- **THEN** search returns only pages that meet both conditions

#### Scenario: A duplicate bound disagrees

- **WHEN** a caller supplies different values for `updated_before` in the two locations
- **THEN** search reports the conflicting field and asks for a single value

#### Scenario: An update time lacks precision

- **WHEN** a result surface reports date uncertainty, the bound names an hour and a hit records only that day
- **THEN** the hit reports the same ordering uncertainty for either location

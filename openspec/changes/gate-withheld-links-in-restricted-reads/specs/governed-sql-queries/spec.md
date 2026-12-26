## MODIFIED Requirements

### Requirement: Cached copies never outlive their basis

The system SHALL cache only plain whole-field columns of a collection under uniform release. The cache key SHALL bind the principal, the authorization, the store lineage, the collection, the column set and the collection's freshness basis. Link columns, `__ref` columns, member paths, copies under mixed release and a restricted caller's copies SHALL be copied on every call. The cache SHALL be bounded by bytes per store.

#### Scenario: A visible change refreshes the copy

- **WHEN** a caller queries a collection, a row in it changes, and the caller sends the same statement again
- **THEN** the second result reflects the change

#### Scenario: Policy changes after a copy

- **WHEN** a caller queries a collection, the owner then withholds a field from that caller, and the caller sends the same statement again
- **THEN** the second call fails as for an absent column

#### Scenario: Two principals

- **WHEN** the owner and a restricted principal send the same statement in turn
- **THEN** each result equals the result of a run with an empty cache

#### Scenario: A restricted caller repeats a statement

- **WHEN** a restricted caller sends the same statement twice
- **THEN** each call copies the rows again and reports no cached copy

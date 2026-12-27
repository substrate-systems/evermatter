## REMOVED Requirements

### Requirement: Explicit policy and content authority govern erasure

**Reason**: Its last scenario refuses a storage mode without an erasure implementation, and no such mode is left.
**Migration**: The next requirement carries every other rule and scenario unchanged. Callers change nothing.

## ADDED Requirements

### Requirement: Explicit policy and content authority govern erasure in each storage mode

The system SHALL expose one erasure operation across the shared governed surfaces, in each storage mode of a vault. Host policy SHALL enable identity systems explicitly and default to none. Existing whole-namespace content authority SHALL precede lookup, replay and disclosure, and SHALL be rechecked before effects and terminal release.

#### Scenario: Erasure policy is disabled
- **WHEN** a caller requests erasure while host policy enables no matching identity system
- **THEN** the request refuses before disclosing whether the target exists or changing stored data

#### Scenario: Caller loses content authority
- **WHEN** an earlier authorized caller repeats an erasure after its namespace authority narrows
- **THEN** the forbidden result precedes target lookup and saved-result disclosure

#### Scenario: Discovery advertises an implemented operation
- **WHEN** a consumer qualifies one identity system for serving readiness
- **THEN** an authenticated policy read proves its current enabled state separately from static operation discovery
- **AND** unavailable configuration remains unknown rather than enabled or disabled

#### Scenario: The storage mode changes nothing for the caller
- **WHEN** the same enabled identity system is read and erased in a file-mode vault and in a store-mode vault
- **THEN** the policy read, the arguments, the statuses and the component names are the same

### Requirement: A store-mode erasure uses the removal's commit and proof

In store mode, erasure SHALL use the removal's commit and finish its managed cleanup before reporting completion. The commit SHALL recheck the target and refuse a dependent Source, including a set with a page of another identity. If entries stay, the reply SHALL give their kinds and counts in `copies_stay`, closed folders included. The answer and its records SHALL hold no title, path or text of the Source.

#### Scenario: The cleanup is still running
- **WHEN** the page is gone and one managed place still waits for its cleanup
- **THEN** the call answers pending with the time before a repeat can see progress
- **AND** a later repeat answers complete once every place is clear, also under another operation identifier

#### Scenario: A link arrives between the check and the commit
- **WHEN** another writer saves a page that links to the Source after the check and before the commit
- **THEN** the commit refuses the Source as dependent and nothing is removed

#### Scenario: The capture has a correction or saved comments
- **WHEN** a correction, a comments page or a page with copied text belongs to the captured Source
- **THEN** the call refuses the Source as dependent, because a service never removes other pages with it

#### Scenario: The service stops after the commit
- **WHEN** the service stops between the commit and the custody record of the cutoff
- **THEN** the next call continues the same erasure, also when host policy no longer admits a new one

#### Scenario: The vault moved to the store during an erasure
- **WHEN** a published page is absent and the store holds no record of its removal
- **THEN** the call answers unknown and never complete

#### Scenario: A backup from before the erasure exists
- **WHEN** every managed place is clear and an earlier backup still holds the Source
- **THEN** the call answers complete for the managed places, and it does not claim that no backup holds the Source

#### Scenario: A staged copy or a replica stays
- **WHEN** managed cleanup has ended and a staged copy or a replica in a store without delete remains
- **THEN** the call answers complete and gives each retained kind and its count
- **AND** a repeat gives the checked counts without paths or names, also on Cloud

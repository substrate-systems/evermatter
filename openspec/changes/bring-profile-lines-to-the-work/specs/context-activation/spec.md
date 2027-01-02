## MODIFIED Requirements

### Requirement: Readable Cross-Page Unit Replacements Retire Current Context

For callers with unrestricted source access, stance, domain profiles and recorded positions SHALL omit a unit that a valid successor on a live or historical governed authoring page names through an exact cross-page relation with replacing behaviour. The original unit SHALL remain readable through its existing reference. Shared projections SHALL remain independent of these cross-page edges.

#### Scenario: The replacement comes from outside the current-context set

- **WHEN** a later inspection replaces one unit in the standing equipment summary through an exact typed link
- **THEN** activation omits that unit from the current lines
- **AND** another unit beside the predecessor remains current
- **AND** the original unit remains readable at its reference

#### Scenario: A newer unlinked claim is available

- **WHEN** a newer inspection supplies similar text without an exact replacement relation
- **THEN** the newer inspection alone does not retire the older unit

#### Scenario: The successor is withheld

- **WHEN** a caller can read the predecessor but cannot read the cross-page successor
- **THEN** the predecessor's current-context state, counts and public metadata agree with the state in which the successor is absent

## ADDED Requirements

### Requirement: An Unfinished Lookup For Replaced Units Says So And Ends

If the lookup for admitted claims is incomplete, recorded positions SHALL be unavailable, and stance and domain profiles SHALL be served with `unchecked`. A lookup that its time limit ends SHALL get more time on a later recall, up to a fixed longest time. The number and the size of the replacing pages SHALL end it only as a guard against a runaway.

#### Scenario: A recall right after a save

- **WHEN** a page is saved, and a recall comes before the lookup for replaced units can finish
- **THEN** `stance` and `domain_profiles` hold the same lines as before the save, and `unchecked` in each says that a later change may not be shown
- **AND** neither a release decision nor a generation depends on it, and the start-of-turn hook prints that sentence
- **AND** recorded positions are unavailable

#### Scenario: The lookup has caught up

- **WHEN** the lookup then knows that the saved page replaces a profile line
- **THEN** the next recall leaves that line out and carries no `unchecked`

#### Scenario: Many pages replace one line

- **WHEN** seventy pages replace one rule, and all of them can be read
- **THEN** the lookup finishes and the rule is left out

#### Scenario: The lookup needs longer than its first limit

- **WHEN** the time limit ends the lookup of one recall
- **THEN** the lines carry `unchecked`, and a later recall gives the lookup more time and leaves the replaced line out

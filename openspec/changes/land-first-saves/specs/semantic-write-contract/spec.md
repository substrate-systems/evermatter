## ADDED Requirements

### Requirement: A First Page Records The Reviewed-None Decision It Carries
A creation that would receive the automatic bootstrap disposition and carries a reviewed-none decision SHALL record that decision and its reason in place of the bootstrap record. A decision that lacks a valid reason or, on a named draft, the draft's hash SHALL be reported as ignored and SHALL NOT refuse the creation. Validation and commit SHALL agree. A creation without a decision SHALL keep the bootstrap disposition.

#### Scenario: The reason of the first page carries later edits
- **WHEN** the first page of an empty governed corpus is created with a reviewed-none reason, a second eligible page is added, and the first page is then edited without gaining a connection
- **THEN** the edit commits without asking for relation review and the disposition reports the recorded reason
- **AND** the reply to the first creation does not say that the reason was not recorded

#### Scenario: An incomplete decision does not refuse the first page
- **WHEN** the first page of an empty governed corpus is committed from a named draft with a reviewed-none reason but no hash
- **THEN** the page commits with the automatic bootstrap disposition and one warning that the review fields were ignored

## ADDED Requirements

### Requirement: A reader gets no rules for saving
When the caller's sign-in may only read, `activate_context` SHALL attach neither `capture_policy` nor `capture_scopes`, in no form, and the reply's `omitted` SHALL name neither. This outranks the requirements that owe a caller either block. The condition SHALL be the one that refuses a save from that sign-in.

#### Scenario: A sign-in approved for reading only
- **WHEN** a person approved a sign-in for reading only, and it asks for a recall without a continuity token
- **THEN** the reply carries neither block, and `omitted` names neither

#### Scenario: A sign-in that may write
- **WHEN** the same request comes through a sign-in that may write
- **THEN** the reply carries both blocks that it is owed

#### Scenario: A caller without such a sign-in
- **WHEN** a local client or a key asks for a recall
- **THEN** it is owed both blocks as before

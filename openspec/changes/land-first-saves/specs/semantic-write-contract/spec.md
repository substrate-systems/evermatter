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

### Requirement: A Line Type Sent As The Kind Labels The Replacement
When `supersede_observation` names no category and its `kind` is no governed kind but a registered category, the replacement SHALL take that value as its category. Any other unregistered kind SHALL be refused with the kinds that the page admits, and the refusal SHALL name `category` as the place of a line's type.

#### Scenario: A changed fact
- **WHEN** a caller replaces a line with `kind: fact` and no category
- **THEN** the replacement is stored with the category `fact`

#### Scenario: A misspelt kind
- **WHEN** a caller replaces a line with a kind that is neither a governed kind nor a registered category
- **THEN** the write is refused, the refusal lists the admitted kinds, and the page keeps its bytes

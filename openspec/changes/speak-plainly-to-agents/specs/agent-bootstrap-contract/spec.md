## ADDED Requirements

### Requirement: Grounding rules reach every client

The server instructions, the Records and Planning section of the compact `read_instructions` profile and the shipped skill SHALL carry three rules in plain words: check Records and the newest notes before recommending a purchase or saying what the person owns, has ordered or has decided; check, or report, what memory says it could not check; and treat a price, stock level or offer from memory as holding only for its date. The rules SHALL name no person, product or subject beyond generic ones.

#### Scenario: A hookless client reads the rules
- **WHEN** a client with no hooks and no skill reads only the server instructions and the tool descriptions
- **THEN** it is told to check Records before saying what the person has, to check or report what memory could not check, and to date or verify prices

#### Scenario: Compact bootstrap carries the rules
- **WHEN** a client reads `read_instructions` with the compact profile
- **THEN** its Records and Planning section carries the three rules in full as one block, within that section's bound
- **AND** the always-served core keeps its existing size bound, because the server instructions already carry the rules in short form

#### Scenario: A newer outcome beats older deliberation
- **WHEN** the skill or compact profile states the first rule
- **THEN** it says that a newer recorded outcome, such as an order, overrides an earlier recommendation

#### Scenario: A price is saved only from a source read in the turn
- **WHEN** the skill or compact profile states the third rule
- **THEN** it says to give the price's date or check a live source, and to save a price only from a source read in that turn, with its date

#### Scenario: The Records tools carry the first rule
- **WHEN** a client reads the `query_records` and `recall_context` descriptions
- **THEN** each carries the first rule in short form

### Requirement: Skill and hook text explains each mechanism by its purpose

The shipped skill, its workflow skills and the hook nudge texts SHALL explain a mechanism that the agent must take part in by its purpose, and SHALL NOT name one that it does not take part in. The skill SHALL ask for the session policy once, passing the skill-contract value so that the server can say whether the skill is out of date, and SHALL fall back to the compact profile. The hook nudge texts SHALL pass the identifier test that the server instructions pass.

#### Scenario: The opening section is plain
- **WHEN** an agent reads the shipped skill's opening section
- **THEN** it learns to read the session policy once and to fall back to the compact policy
- **AND** it meets no capability hash, discovery fingerprint, fallback profile flag or envelope field

#### Scenario: A rule that depended on a hash is restated by purpose
- **WHEN** the skill says which tools the agent may call
- **THEN** it says to use only the tools that this connection lists, without naming a capability hash

#### Scenario: Hook nudges are plain
- **WHEN** the hook nudge texts are checked
- **THEN** each identifier they name resolves to a tool name, a field of some tool or a reply-contract key

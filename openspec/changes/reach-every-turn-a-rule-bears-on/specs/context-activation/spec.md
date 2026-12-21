## ADDED Requirements

### Requirement: The Stance Names What It Leaves Out
When the stance's bound cannot hold every current line, the stance SHALL carry the whole lines that fit, then titled references to the others while they fit, then a count of the rest. Its state SHALL be `partial` with reason `truncated`. The compact reply and the hook text SHALL keep the references, the count and the state. A caller that holds the same stance SHALL get `unchanged`.

#### Scenario: More lines than the bound holds
- **WHEN** the global profile holds more text than the stance's bound
- **THEN** the compact reply names the lines left out and says `partial`

### Requirement: Every Count Is Decided Before The Reply Leaves
A block that counts units which it does not serve SHALL decide each counted unit again at terminal egress. The stance and the skills list SHALL follow this rule as `positions` does. A counted unit that the caller may no longer see SHALL make the block `unavailable` with reason `guard`.

#### Scenario: A page hidden after the stance was compiled
- **WHEN** the policy hides a page that the stance only counted, before the reply leaves
- **THEN** the stance is `unavailable` with reason `guard`

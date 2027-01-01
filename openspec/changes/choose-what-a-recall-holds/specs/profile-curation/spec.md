## MODIFIED Requirements

### Requirement: The connected agent proposes and the owner confirms

The review queue `upkeep` SHALL list a due `upkeep_profile_curation` item to the connected agent, and a session start MAY surface it within the existing upkeep caps. A recall SHALL NOT carry it.
The item SHALL name the profile, its evidence references and the governed edit route.
The agent SHALL judge the candidate units with its own model, and SHALL propose the exact lines that would result.
A profile edit SHALL commit only with the owner's confirmation of those exact lines. An explicit owner request for that exact edit supplies it.

#### Scenario: A proposal waits for the owner

- **WHEN** the agent proposes adding a line to the games profile
- **THEN** the page is unchanged until the owner confirms that line

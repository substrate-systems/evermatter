## ADDED Requirements

### Requirement: The listed Claude edition has no compact fallback

The skills of the listed Claude edition SHALL NOT request the portable compact contract. This edition is exempt from the compact fallback of the requirements "Intent-scoped skill loading", "Portable operating contract" and "Skill-aware live-state loading". When the server rejects the session call, its skills SHALL keep their own rules and tell the agent to save nothing unasked.

#### Scenario: The session call is rejected

- **WHEN** an agent with the listed Claude edition asks for live state and the server rejects the call
- **THEN** the skill tells it to go on with the edition's own rules, and to save only what the person asks for

## ADDED Requirements

### Requirement: The start of a session gets its profiles before the listing

On an empty turn without a focus, recall SHALL compile the domain profiles before the skills listing. Otherwise the listing SHALL stay before every stage that reads the turn. The registers of served profiles SHALL be compiled while a small share of the request's time is left, also when no other stage may start.

#### Scenario: The listing uses all the time

- **WHEN** a hook sends an empty turn for a project with a profile, and the listing runs into the deadline
- **THEN** the reply holds the profile, and the listing says that items may be missing

#### Scenario: A turn with words

- **WHEN** a turn with words runs short of time after the listing
- **THEN** the listing is complete

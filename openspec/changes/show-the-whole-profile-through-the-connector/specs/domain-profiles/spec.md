## ADDED Requirements

### Requirement: A connector recall brings the whole profile of the product

When a recall reply over the connector brings the profile of a product, it SHALL bring every line of the first product's profile that the caller may see, up to the ceiling of the session start, beside the caller's `max_chars`. It SHALL count the lines that the ceiling leaves out. When the whole profile cannot be read, the reply SHALL keep the shorter one with its count. The engine's packet SHALL NOT change for it.

#### Scenario: A goal past the old cut
- **WHEN** an assistant without hooks recalls for the first time about a product whose profile is longer than the engine's budget
- **THEN** the reply holds every line of that profile

#### Scenario: The conversation holds the profile
- **WHEN** the next recall of the conversation is about the same product and the profile did not change
- **THEN** the reply does not repeat it

#### Scenario: The caller asked for a small reply
- **WHEN** the caller names a `max_chars` below the default
- **THEN** the reply keeps to it and says how many profile lines are missing

#### Scenario: A line that the caller may not see
- **WHEN** a release rule withholds one line from this caller
- **THEN** the reply holds the other lines, and nothing in it shows that a line is withheld

### Requirement: Cut skills keep their names

When a recall reply is too long for the skills' descriptions, it SHALL still name the skills, up to a fixed bound, and count the names that it leaves out.

#### Scenario: No room for descriptions
- **WHEN** the reply has no room for the skills' lines
- **THEN** it names them, and one of the names opens the skill in `read_page`

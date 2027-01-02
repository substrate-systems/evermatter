## ADDED Requirements

### Requirement: The owner can mark a skill as always shown

A skill page with `always-show: true` SHALL have the invocation mode `always`, unless another key or its status keeps it from being offered. The listing SHALL hold such skills before all others.

#### Scenario: A marked skill that is switched off

- **WHEN** a marked skill also has `disable-model-invocation: true` or a status that switches it off
- **THEN** no recall shows it

#### Scenario: A list with no room for every skill

- **WHEN** the list has room for one line and the marked skill is the last by name
- **THEN** that line is the marked skill's

### Requirement: A recall shows the marked skills at any size

A recall through the connector SHALL move at most three marked skills from the released listing to `always`, each with its name, when to use it and its reference. It SHALL say beside them that the owner wants them used unasked. A reply that is cut to its size SHALL give up every other optional block before these, except the first lead that the message found.

#### Scenario: A short reply to a message that names no skill

- **WHEN** the owner marked a skill, the whole list does not fit the reply, and the message shares no word with the skill
- **THEN** the reply carries the marked skill with its reference, and `omitted` still names the skills list

#### Scenario: The size holds only the status

- **WHEN** a caller asks for a size that holds the status of a recall and nothing more
- **THEN** the recall answers without the marked skill and is not refused because of it

#### Scenario: A caller who cannot see the page

- **WHEN** the released listing does not hold a marked skill
- **THEN** the reply neither shows it nor says that one exists

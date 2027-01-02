## ADDED Requirements

### Requirement: The owner can mark a skill as always shown

A skill page with `always-show: true` SHALL have the invocation mode `always`, unless another key or its status keeps it from being offered. Marked skills SHALL come in `always`, within 1200 characters, and a marked skill without room there SHALL stand first in the listing, which `always_advice` then says.

#### Scenario: A marked skill that is switched off

- **WHEN** a marked skill also has `disable-model-invocation: true` or a status that switches it off
- **THEN** no recall shows it

#### Scenario: More marked skills than `always` has room for

- **WHEN** the owner marks four skills and two of them fit
- **THEN** `always` holds two, the other two stand first in the listing, and `always_advice` says so

#### Scenario: A caller who cannot see the page

- **WHEN** a caller may not see a marked skill
- **THEN** the reply neither shows it nor says that one exists

### Requirement: A recall shows the marked skills on every turn and at any size

`always` SHALL stay outside `generation` and SHALL be sent on every turn, also when the listing is `unchanged`. `always_advice` SHALL say that the owner wants these skills used unasked. A reply that is cut to its size SHALL give up every other optional block before these, except the first lead that the message found.

#### Scenario: A later turn of a conversation

- **WHEN** a caller that holds the listing sends a turn that names no skill
- **THEN** the listing comes back `unchanged` and the reply carries the marked skill with its reference

#### Scenario: A short reply to a message that names no skill

- **WHEN** the whole list does not fit the reply, and the message shares no word with the marked skill
- **THEN** the reply carries the marked skill with its reference, and `omitted` still names the skills list

#### Scenario: The size holds only the status

- **WHEN** a caller asks for a size that holds the status of a recall and nothing more
- **THEN** the recall answers without the marked skill and is not refused because of it

## MODIFIED Requirements

### Requirement: The catalogue's listing does not depend on the turn

Whole items SHALL fit within `skills_max_chars`: skills before collections, each in name order, but marked skills without room in `always` before all others.
The listing, `omitted` and `generation` SHALL NOT depend on the turn.

#### Scenario: A catalogue that fits ignores the turn

- **WHEN** every visible item fits within `skills_max_chars`
- **THEN** the catalogue lists them all in fit order, whatever the turn touches

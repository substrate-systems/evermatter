# agent-bootstrap-contract delta

## ADDED Requirements

### Requirement: A Stop hook asks less often while no person writes

While the Stop hook has seen no words of a person since its last capture check, the next capture check SHALL wait at least 30 minutes, or the pause of the level where that is longer. The episode ask SHALL follow the same rule, counted from the last episode ask. Words of a person since the last ask SHALL restore the pause of the level, also when a later turn is the one that ends.

The hook SHALL keep the pause of the level in a session where no prompt hook ever left the mark of a person's turn, and SHALL keep a pause that the environment sets. The check of written files SHALL keep its own pace.

#### Scenario: A notification wakes a session soon after a check

- **WHEN** a check came after the person's last words, and a turn that a notification started ends after the pause of the level but within 30 minutes of that check
- **THEN** no check comes

#### Scenario: A long autonomous session

- **WHEN** a turn that a notification started ends with a landing 30 minutes after the last check
- **THEN** the check comes

#### Scenario: The person wrote within the pause

- **WHEN** a person's turn ended within the pause of the level and got no check, and a notification's turn with a landing ends after that pause
- **THEN** the check comes

#### Scenario: A client without the mark

- **WHEN** no prompt hook ever left a mark in the session
- **THEN** every check keeps the pause of the level

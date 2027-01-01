## ADDED Requirements

### Requirement: A keep-secret save is not reused by payload

A keep-secret save SHALL make a Source of its own, also when a live Source holds the same payload. This is the one exception to "A capture whose payload is already stored reuses the earlier Source".

#### Scenario: The same text is stored without the mark

- **WHEN** a person asks to keep a text that an ordinary Source holds already
- **THEN** the save makes a marked page, and the ordinary Source stays as it was

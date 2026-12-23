# Spec Delta

## ADDED Requirements

### Requirement: Bootstrap names every open latency item

While the installed judge holds an open item, `bootstrap` SHALL tell every client in `latency`. The compact core SHALL name the oldest item's command and count the others. The compact sections SHALL give the oldest item in one sentence and name the next four. The full profiles SHALL give every item's figures.

#### Scenario: A client starts while an item is open

- **WHEN** a client that made no call starts a session while an item is open
- **THEN** the compact core's `latency` names the slow command and where to read the rest
- **AND** `diagnostics_reading` says what made it slow and the last good release

## MODIFIED Requirements

### Requirement: Bootstrap surfaces a recall latency regression to the client experiencing it

The `bootstrap` response SHALL carry a `latency` block only while the latency
watch reports a breach for the calling client or a latency item is open. Per
breaching tool it SHALL list the name, the deep flag, the sample count,
`p50_ms`, `p90_ms`, `ceiling_ms` and the dominant spans with their time and
calls. It SHALL be computed from memory, never from the ledger file or vault
content. With neither, the response SHALL keep the shape it has without this.

#### Scenario: A healthy service leaves bootstrap unchanged

- **WHEN** the watch reports no breach for the calling client and no item is open
- **THEN** the bootstrap response has no `latency` key, on every profile

#### Scenario: A breaching client is told what is slow

- **WHEN** the calling client's plain recall p90 is over its ceiling with enough samples
- **THEN** the bootstrap response's `latency` names the tool, `samples`, `p50_ms`, `p90_ms`, `ceiling_ms` and the dominant spans
- **AND** no query text, path or excerpt appears in the block

#### Scenario: Another client's breach is not this client's

- **WHEN** only a different client's recalls are over the ceiling and no item is open
- **THEN** this client's bootstrap response has no `latency` key

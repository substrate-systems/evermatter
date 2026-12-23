## ADDED Requirements

### Requirement: A committed note names the addresses that no Source holds

When a compiled note or an observation commits with a web address that the page did not have before, and no live Source that the caller may read holds that address, the reply SHALL name the address. It SHALL say to keep the text with `save_source` when the person gave it or the agent or a helper read it, and to ignore the line otherwise. It SHALL NOT refuse, delay or change the write, and SHALL NOT appear while `proactive_capture` is `off`.

#### Scenario: A discussed article was not kept

- **WHEN** a person pastes an article with its address, and the agent saves a note that names the address while no Source holds it
- **THEN** the reply of that save names the address and `save_source`

#### Scenario: The article is already a Source

- **WHEN** a note names an address that a live Source holds in its canonical form
- **THEN** the reply does not name that address

#### Scenario: The index cannot answer

- **WHEN** the index cannot say whether a Source holds the address
- **THEN** the note commits as usual and the reply names no address

#### Scenario: A protected Source is not disclosed

- **WHEN** the only Source that holds the address is one that the caller may not read
- **THEN** the reply says that no Source which the caller can read holds it, and gives no other sign of that Source

### Requirement: The address line is bounded and does not repeat

A reply SHALL name at most three addresses. An address that the page already had SHALL NOT be named again. The service SHALL keep a bounded memory of the addresses that it named to a caller and SHALL NOT repeat one while the memory lasts. It SHALL stay quiet about a host after three of its addresses were named and none became a Source. An address without a path and a query, or of a local host, SHALL NOT be named. The check SHALL run after the commit, hold no lock and end at a fixed time limit.

#### Scenario: An edit keeps an old address

- **WHEN** an edit changes a page that already carries an address and leaves that address in place
- **THEN** the reply does not name it

#### Scenario: A second page carries the same address

- **WHEN** a reply named an address, and the same caller soon saves another note with it
- **THEN** the second reply does not name it

#### Scenario: Links that are never sources

- **WHEN** three notes each name another pull request of one host and no Source is saved for any of them
- **THEN** the reply to a fourth such note names no address of that host

#### Scenario: A page of links

- **WHEN** a note commits with twenty new addresses that no Source holds
- **THEN** the reply names three of them and gives no list of the rest

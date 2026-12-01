## ADDED Requirements

### Requirement: Maps responses serve the registers of the touched domains

Unless `EXOMEM_ACTIVATION_PROFILES=off`, each maps response SHALL carry `domain_registers`, with one register for each domain that profile selection touches, including a domain with no profile page.
A register SHALL list up to eight keys tied to the domain or its ancestors, each with its registry name, and a `keys_omitted` count.
The block SHALL read registry data only, and a change to `vocabulary-topics` SHALL reach the next maps response.

#### Scenario: A turn about dentistry carries its specialised vocabulary

- **WHEN** a turn touches `dentistry`, which has no profile page, and its parent `health` has three relations and one entity type tied to it
- **THEN** `domain_registers` lists those four keys for `dentistry`, ordered by registry and then key, each with its registry name, and `keys_omitted` is 0

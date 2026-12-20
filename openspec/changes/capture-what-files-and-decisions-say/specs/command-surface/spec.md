## MODIFIED Requirements

### Requirement: Subject domain is an independent open vocabulary

Source, note and Evidence capture SHALL accept an optional subject domain, resolved through the open-vocabulary rules of source kind and held independent of it; `create_note` and `save_evidence` SHALL store it in the page's `topics`. Any valid kind and domain SHALL combine. A key that closely resembles a registered key (`DOMAIN_NEAR_MISS`) SHALL be refused at entry, naming the registered key. A capture with no domain SHALL be stored without one. Built-in domains SHALL be generic.

#### Scenario: A previously unseen meaningful domain is accepted

- **WHEN** a source is captured with a subject domain the product has never seen, which normalizes to a valid canonical key
- **THEN** the capture succeeds
- **AND** the stored domain is the canonical form of the supplied value
- **AND** no code change or schema migration was required

#### Scenario: Kind and domain vary independently

- **WHEN** sources are captured pairing the same kind with different domains, and the same domain with different kinds
- **THEN** every combination succeeds
- **AND** each stored source carries exactly the kind and domain supplied for it

#### Scenario: Domain may be omitted

- **WHEN** a source is captured with a kind but no domain
- **THEN** the capture succeeds
- **AND** the stored source declares no domain

#### Scenario: A note and an Evidence file take the domain

- **WHEN** `create_note` and `save_evidence` are called with a registered domain
- **THEN** each page's `topics` hold that key

#### Scenario: A near miss of a registered domain is refused

- **WHEN** a save tool is called with a domain that closely resembles a registered key
- **THEN** the call is refused at entry, before anything is stored, with `DOMAIN_NEAR_MISS`
- **AND** the refusal names the registered key to send

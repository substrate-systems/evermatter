## MODIFIED Requirements

### Requirement: Subject domain is an independent open vocabulary

Source, note and Evidence capture SHALL accept an optional subject domain, resolved through the open-vocabulary rules of source kind and held independent of it; the three tools SHALL store it in the page's `topics`. Any valid kind and domain SHALL combine. A near miss of a registered key SHALL warn, naming the registered key, and still save. A capture with no domain SHALL be stored without one. Correcting a source's domain SHALL correct it in `topics`. Built-in domains SHALL be generic.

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

#### Scenario: A note, an Evidence file and a source take the domain

- **WHEN** `create_note`, `save_evidence` and `save_source` are called with a domain
- **THEN** each page's `topics` hold that key

#### Scenario: The domain merges into the caller's topics

- **WHEN** a capture sends a domain and its own `topics`
- **THEN** the page's `topics` hold both, and the caller's topics are not overwritten

#### Scenario: A corrected domain moves in the topics

- **WHEN** a source captured with a domain is reclassified to another domain
- **THEN** its `topics` hold the new domain in place of the old one, and its other topics stay
- **AND** reverting the correction restores the old domain in both
- **AND** once a source has been corrected, a topic that no correction wrote stays after a revert or a further correction, also when it equals the source's domain

#### Scenario: A near miss warns and still saves

- **WHEN** a save tool is called with a domain that closely resembles a registered key
- **THEN** the save succeeds
- **AND** the reply carries a warning that names the registered key

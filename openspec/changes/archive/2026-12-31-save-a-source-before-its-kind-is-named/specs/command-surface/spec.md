## REMOVED Requirements

### Requirement: An agent-facing capture names its source kind

**Reason**: The refusal made the caller send the source again, or lost it. The kind can be set on the stored source.
**Migration**: Use "A capture without a source kind is saved with its kind open".

### Requirement: A capture with no agent in the loop is recorded as unclassified

**Reason**: Every capture surface now follows one rule, so no surface needs an exception.
**Migration**: Use "A capture without a source kind is saved with its kind open".

## MODIFIED Requirements

### Requirement: Reclassification changes classification metadata and nothing else

The operation SHALL leave the source's body byte-identical. It SHALL change only the classification fields, the fields recording the correction itself, and, for a first kind, the `sensitivity` default (`sensitivity-classification`).

It SHALL NOT alter the source's stable identity, its capture timestamp, its recorded origin, its tags, or the list of compiled notes that have ingested it.

#### Scenario: The body survives a correction unchanged

- **WHEN** a source with body content is reclassified
- **THEN** the body after the correction is byte-identical to the body before it

#### Scenario: Identity and provenance fields survive a correction

- **WHEN** a source carrying a stable identity, a capture timestamp, an origin, tags, and ingested-into entries is reclassified
- **THEN** every one of those values is unchanged

### Requirement: Reclassification relocates the source to the projection its new classification implies

The operation SHALL move the source to the location the deterministic projection derives from its corrected kind and domain, and SHALL apply the same path-safety guarantees capture applies.

When the corrected classification projects to the location the source already occupies, the operation SHALL update the metadata and report that no relocation was required.

A restricted writer's source that lies in its inbox SHALL move inside that inbox, as its capture was placed.

#### Scenario: A corrected source lands at its new projected location

- **WHEN** a source is reclassified to a kind and domain that project elsewhere
- **THEN** the source file exists at the projected location
- **AND** no file remains at the previous location

#### Scenario: A correction that does not change the projection moves nothing

- **WHEN** a source is reclassified such that the projection resolves to its current location
- **THEN** the metadata is corrected
- **AND** the operation reports that no relocation occurred

#### Scenario: A restricted writer settles the kind of its own source

- **WHEN** a restricted writer reclassifies a source in its inbox
- **THEN** the source moves to the folder of the new kind inside that inbox

#### Scenario: An unsafe corrected value never reaches a path

- **WHEN** a reclassification supplies a value that cannot normalize into a safe canonical key
- **THEN** the operation is refused
- **AND** the source is neither moved nor modified

## ADDED Requirements

### Requirement: A capture without a source kind is saved with its kind open

Every capture surface SHALL save a source that names no source kind, in the first call, unless kinds there give privacy labels. It SHALL record the kind that the registry declares as `unchosen` and active (`unclassified`) and file the source in its folder. A supplied kind that the registry declares as `unchosen` (`unclassified`, or the retired `other`) SHALL count as no kind. Code SHALL read that attribute and SHALL NOT hold the keys. It SHALL infer no kind from the material.

#### Scenario: A capture without a kind is saved

- **WHEN** an agent captures text, files or an upload without a source kind
- **THEN** the source is saved in that call with the kind `unclassified`

#### Scenario: A kind that records no choice counts as none

- **WHEN** a capture supplies the kind `other` or `unclassified`
- **THEN** the source is saved with the kind `unclassified`, and nothing new is filed under `other`

#### Scenario: A queued capture gives the same result

- **WHEN** a capture without a kind waits in the queue and is replayed
- **THEN** the source is saved with the kind `unclassified`

#### Scenario: A legacy-vault import is unclassified

- **WHEN** a legacy-vault file is copied in as a source
- **THEN** the copy records the kind `unclassified`

#### Scenario: A new slug registers its kind

- **WHEN** an agent captures with a kind the vault has never seen
- **THEN** the capture succeeds at that kind's projected folder
- **AND** the vault's registry now carries the kind

### Requirement: A vault whose source kinds give privacy labels asks for the kind

Where a kind of the vault gives its sources a privacy label, a call that names no kind and states no sensitivity SHALL be refused with `SOURCE_KIND_REQUIRED` before any byte is fetched or written, so that no source stands without the label that its kind gives. The refusal SHALL say what to send. Every other vault SHALL save a source without a kind at once.

An upload without a kind, and a text that a person types in the terminal screens, SHALL be stored in such a vault too. A correction that names no kind SHALL keep the kind of the source that it corrects. An empty sensitivity counts as stated.

#### Scenario: A kind of the vault gives a privacy label

- **WHEN** the registry of a vault gives the kind `lab-report` a sensitivity, and an agent captures a text with no kind and no sensitivity
- **THEN** the capture is refused with `SOURCE_KIND_REQUIRED`, and nothing is written
- **AND** the same call with a kind, or with a sensitivity, is saved

#### Scenario: A person types a thought in such a vault

- **WHEN** a person saves a thought in the terminal screens of that vault
- **THEN** it is saved with the kind `unclassified`

### Requirement: The reply asks for an open source kind

When a saved page has an open kind, the reply SHALL say that the source is saved and its kind is open. Its next step SHALL name one `files.reclassify` call on that page, tell the agent to decide from the content, and say not to save again. A kind that the call names for a source already stored with an open kind SHALL be in that step. The upload receipt SHALL state the open kind in plain words.

#### Scenario: The named call settles the kind

- **WHEN** the agent sends the call from the reply with a kind
- **THEN** the source has that kind, its body is unchanged and it is filed under that kind's folder

#### Scenario: The same text sent again with its kind

- **WHEN** a text that is stored with an open kind is captured again with a kind
- **THEN** no second page is written, and the next step sets that kind on the stored page

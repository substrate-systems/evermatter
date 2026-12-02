# Spec Delta

## ADDED Requirements

### Requirement: A provenance field may record a link's own metadata

A provenance entry MAY set the closed `source` value `link`. Its `link` attribute names its key in the link record, as an `envelope` entry names its envelope key. The shipped pack SHALL declare four such entries: `link_provider`, `provider_id`, `published` and `uploader`. Capture SHALL write a field only when the validated link record states it. Code SHALL branch on `source`, not on an entry key. A vault overlay MAY retire an entry and SHALL NOT add one.

#### Scenario: The shipped pack declares the link fields
- **WHEN** the registry loads the shipped pack
- **THEN** it holds the four link entries, each with `source: link` and its `link` key

#### Scenario: A record omits the uploader
- **WHEN** a link record states no uploader
- **THEN** the Source carries no `uploader` field and no empty value

#### Scenario: An overlay tries to add a link field
- **WHEN** a vault overlay declares a new entry with `source: link`
- **THEN** the registry refuses it

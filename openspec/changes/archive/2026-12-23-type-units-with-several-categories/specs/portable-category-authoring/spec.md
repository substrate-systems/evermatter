## MODIFIED Requirements

### Requirement: Portable Core Category Vocabulary

The versioned `categories.yaml` pack SHALL define the immutable core category keys and their built-in aliases. The system SHALL expose exactly the keys and alias mappings from that pack, including `goal` and its alias `goals`, without a vault overlay. Key and alias normalization SHALL use the existing NFKC, case-fold and whitespace, hyphen and underscore rules.

#### Scenario: Core vocabulary works without an extension registry

- **WHEN** a semantic unit uses `[constraints]` with no semantic-language registry file
- **THEN** the category resolves to core key `constraint`
- **AND** the unit remains authored and retrievable without creating a registry file

#### Scenario: Unknown spelling is not fuzzily coerced

- **WHEN** a syntactically valid category is absent from the exact core alias table and extension registry
- **THEN** resolution preserves its normalized unknown key with status `unregistered`
- **AND** the system does not infer a semantically similar core label

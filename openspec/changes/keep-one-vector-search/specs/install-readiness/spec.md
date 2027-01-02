## MODIFIED Requirements

### Requirement: Deterministic Native Dependency Gates

Native service setup SHALL gate the selected dependency profile before declaring the
service installed or restarted successfully. A hybrid native service SHALL fail the
gate when `sentence-transformers`, `torch`, or `Pillow` are missing.
A media native service SHALL additionally fail the gate when media dependencies are
missing. Remediation SHALL name the locked `uv sync` command for the selected profile.

#### Scenario: Hybrid service missing embeddings fails before success

- **WHEN** native service setup or restart is run for a hybrid profile and
  `sentence-transformers` is not importable
- **THEN** the operation reports failure instead of declaring the service healthy
- **AND** the remediation names `uv sync --frozen --extra embeddings`

#### Scenario: Media service missing media dependencies fails before success

- **WHEN** native service setup or restart is run for a media profile and media
  dependencies are not importable
- **THEN** the operation reports failure instead of declaring the service healthy
- **AND** the remediation names the media extra and any required system tools

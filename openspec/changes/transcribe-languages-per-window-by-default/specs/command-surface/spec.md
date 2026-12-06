## ADDED Requirements

### Requirement: Reprocess Accepts A Language Check

`process_media` SHALL accept `check_languages` on the `reprocess` operation, with the same meaning on MCP, REST and CLI. It SHALL refuse `check_languages` on `process`, on media without speech, and together with a language code or `multilingual: false`.

#### Scenario: A checked reprocess on every surface

- **WHEN** a caller sends `reprocess` with `check_languages: true` through MCP, REST or CLI
- **THEN** each surface queues the same job with the language check

#### Scenario: A check with a forced language

- **WHEN** a caller sends `reprocess` with `check_languages: true` and a language code
- **THEN** the request is refused with a reason that a forced language leaves nothing to check
- **AND** no job is queued

## MODIFIED Requirements

### Requirement: Media Processing Accepts A Language Mode

`process_media` SHALL accept `language` and `multilingual` on the `process` and `reprocess` operations, with the same meaning on MCP, REST and CLI. An omitted `multilingual` SHALL mean the default: per-window detection where the speech engine supports it. `true` SHALL ask for per-window detection and `false` for one language detected once. Each schema SHALL keep omission distinct from `false`. A language or mode SHALL be refused on media without speech.

#### Scenario: Parity across surfaces

- **WHEN** a caller sends `process` with `multilingual: true` through MCP, REST or CLI
- **THEN** each surface queues the same job with the multilingual mode

#### Scenario: An omitted mode is not a request

- **WHEN** a caller sends `process` for a recording with neither `language` nor `multilingual`
- **THEN** the job runs with the default and pins no mode on the sidecar

#### Scenario: A language mode on a document

- **WHEN** a caller sends `process` with a language for a PDF
- **THEN** the request is refused with a reason that a language applies to speech media only

#### Scenario: A declaration on a completed transcript

- **WHEN** a caller sends `process` with a language or the multilingual mode for media whose transcript is already complete
- **THEN** the request is refused with a reason that `reprocess` replaces a complete transcript
- **AND** no job is queued

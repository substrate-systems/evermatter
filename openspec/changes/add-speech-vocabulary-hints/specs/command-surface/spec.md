## ADDED Requirements

### Requirement: Media Processing And Uploads Accept Hints

`process_media` SHALL accept `hints` on the `process` and `reprocess` operations, and an upload's file handle SHALL accept `hints`, with the same meaning on MCP, REST and CLI: a list of terms for the recording. Each SHALL refuse `hints` on media without speech, an invalid term, and more terms than the per-recording limit, through one term validator, naming the term or the limit.

#### Scenario: Hints on every surface

- **WHEN** a caller sends `process` with `hints: ["Vantor"]` through MCP, REST or CLI
- **THEN** each surface queues the same job
- **AND** the sidecar declares the same hints

#### Scenario: Hints at upload

- **WHEN** an upload's file handle carries `hints: ["Vantor"]`
- **THEN** the recording's first transcription decodes with "Vantor"

#### Scenario: Hints on an engine that applies none

- **WHEN** the configured speech engine has a hints budget of 0
- **AND** a caller sends `process` with `hints`
- **THEN** the reply says that hints are off on that engine

#### Scenario: Hints on a document

- **WHEN** a caller sends `hints` for a PDF
- **THEN** the request is refused with a reason that the file has no speech
- **AND** no job is queued

## MODIFIED Requirements

### Requirement: The upload handoff has an import lane

`upload_files` SHALL accept the lane `import` on a personal server, which SHALL imply a held upload and require `expected_sha256`. An Exomem Cloud principal SHALL be refused with `UPLOAD_LANE_UNAVAILABLE`, which names no command. The reply SHALL keep the handoff descriptor and add `send`, the values for the packaged block, and `next`, the `manage_memory` `imports.file` call with the descriptor's token as `upload`. It SHALL carry no shell line.

#### Scenario: Import bytes keep their own rules

- **WHEN** an import archive is held
- **THEN** only `imports.file` redeems it, for the login that holds it, and it charges no media allowance
- **AND** the bearer upload routes and `exomem attach` do not accept the lane
- **AND** the held upload keeps the held-upload cap, count and one-hour life

#### Scenario: An import upload is admitted over a full media allowance

- **WHEN** the media allowance is exhausted and an agent sends an archive with the lane `import`
- **THEN** the upload is held, and an upload with the lane `source` of the same size is refused with `MEDIA_ALLOWANCE_EXCEEDED`

#### Scenario: Exomem Cloud refuses the lane

- **WHEN** a Cloud principal calls `upload_files` with the lane `import`
- **THEN** the call is refused with `UPLOAD_LANE_UNAVAILABLE`, which names no command, and no ticket is issued

#### Scenario: The reply names both steps

- **WHEN** an agent calls `upload_files` with the lane `import`
- **THEN** the reply carries `send` values and a `next` that names the `imports.file` call with the descriptor's token
- **AND** the reply holds no shell line

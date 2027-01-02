## ADDED Requirements

### Requirement: Personal installs select preview generation by default

When the media engine setting is absent, a personal install SHALL select the preview engine and a Cloud cell SHALL select no engine. An explicit engine list SHALL replace the defaults, including when the list is empty. Image and video preview work SHALL use the existing bounded worker and PDF previews SHALL continue to render the first page on an authorised request.

#### Scenario: An earlier filing is found at startup

- **WHEN** startup finds a previously bound filing whose version has no recorded preview demand
- **THEN** startup adds no preview demand or job for that version

#### Scenario: A person requests media backfill

- **WHEN** a person runs media backfill with preview generation enabled
- **THEN** backfill records and admits preview demand for eligible earlier image and video filings through the same digest-bound queue
- **AND** repeating backfill does not duplicate or reopen a terminal job for that version

#### Scenario: The preview volume is full

- **WHEN** there is no space to write or flush a preview record and the ledger can still record the outcome
- **THEN** the worker settles the preview as unavailable, with no new claim for that failed version
- **AND** the original and its other media outputs remain intact

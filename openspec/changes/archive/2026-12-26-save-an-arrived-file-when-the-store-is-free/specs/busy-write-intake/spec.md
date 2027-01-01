## ADDED Requirements

### Requirement: A kept save keeps its accessible held uploads

In addition to the staged files in “A kept save keeps its staged files”, a kept save SHALL pin each unstaged held file that its call sends and its request can open. It SHALL use the hold's current binding, link the payload under the hold's claim lock, and verify its size and SHA-256 before publishing the pin with the row. The original hold SHALL remain available under its original binding and deadline. Cancelling that hold SHALL leave the row's pin available.

#### Scenario: Another session redeems the kept file

- **WHEN** a save is refused before staging a held file and the row pins it
- **THEN** a later session with access to the kept row can redeem its exact bytes after the original hold expires
- **AND** the row releases its pin through the existing landing, dismissal and erasure rules

#### Scenario: A held file cannot be kept

- **WHEN** a hold cannot be opened, is already claimed, or the file would exceed the kept byte allowance
- **THEN** a row whose remaining input fits keeps the rest of the input and identifies the file to attach again in the initial refusal and in the receipt
- **AND** the response reveals no information about a hold the caller cannot open and offers no redeem without the missing file
- **AND** the existing cap rules still apply if the row itself cannot be kept

#### Scenario: The exact save is sent again

- **WHEN** the original session sends the same call using its held files while a redeem of the kept row may run
- **THEN** the two calls use the row's existing claim and only one can save the files
- **AND** a complete save closes the row and releases its pins

#### Scenario: The process stops before the row commits

- **WHEN** the service stops after placing a pin and before committing its row
- **THEN** the existing pending-pin sweep removes the unpublished pin and leaves the original hold in its session

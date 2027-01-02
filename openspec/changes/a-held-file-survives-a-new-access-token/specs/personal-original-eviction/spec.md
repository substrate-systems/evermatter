## MODIFIED Requirements

### Requirement: Several files take one upload call

`upload_files` SHALL take up to eight files in `uploads`, each with `filename`, `size_bytes` and optional `expected_sha256` and `description`, under one lane, scope and category. Before issuing it SHALL check the disk floor for all files together, the media allowance for the files offload stores, and the hold quota for files held together, not tickets that save on arrival. It SHALL issue one ticket per file in order, or none and say why. A top-level file field with `uploads` is refused by name.

#### Scenario: Four files in one call

- **WHEN** `upload_files` is called with four items in `uploads`
- **THEN** the reply lists four tickets in the given order and one send line that sends all four files

#### Scenario: A batch that fits only file by file

- **WHEN** each file fits above the hard floor but the four together do not
- **THEN** `upload_files` refuses with `MEDIA_SPACE_BUSY` naming the four files and issues no ticket

#### Scenario: A held batch above the hold quota

- **WHEN** four files would be held together and the login may hold three
- **THEN** `upload_files` refuses with `HELD_UPLOAD_QUOTA`, says that one login holds at most three files and the stated bytes in all, and issues no ticket

#### Scenario: A batch that saves each file on arrival

- **WHEN** `upload_files` is called with a scope and category and more files than the hold quota allows
- **THEN** the tickets are issued, because each send saves its file and releases its hold

#### Scenario: A batch above the media allowance

- **WHEN** each file fits what remains of the media allowance and the files together do not
- **THEN** `upload_files` refuses with `MEDIA_ALLOWANCE_EXCEEDED` and issues no ticket

#### Scenario: One ticket of a batch

- **WHEN** a person sends the second file with its own ticket
- **THEN** the file is held and the other tickets stay usable

#### Scenario: A top-level file field with `uploads`

- **WHEN** `upload_files` is called with `uploads` and a top-level `filename`
- **THEN** it refuses and says to give `filename` inside each item

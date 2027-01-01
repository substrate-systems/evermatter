## MODIFIED Requirements

### Requirement: An evidence upload can save on arrival

`upload_files` SHALL accept `scope` and `category` together on the lane `evidence` only, with an optional `description`. A call with both and no lane SHALL be taken as lane `evidence`, and its reply SHALL say so. Such a ticket SHALL record its destination when it is issued, and MAY omit `expected_sha256`. When its send holds the bytes, the server SHALL save them through the same command as `save_evidence`, under the ticket's principal, and SHALL reply with the stored receipt.

#### Scenario: One call and one send keep the file

- **WHEN** an agent calls `upload_files(lane="evidence", scope, category)` and the file is sent with the returned ticket
- **THEN** the file is stored under `Evidence/<scope>/<category>/`
- **AND** the send's reply carries `stored_path`, `hash` and `cite`, and no hold remains

#### Scenario: A send cannot redirect the save

- **WHEN** the send carries a `scope` form field
- **THEN** the send is refused and nothing is stored

#### Scenario: A place without a lane is Evidence

- **WHEN** an agent calls `upload_files` with `scope` and `category` and no lane
- **THEN** the ticket is an evidence ticket for that place, and the reply's `outcome` says that the file goes to Evidence

## ADDED Requirements

### Requirement: A refused place names what to change

A call to `upload_files` whose lane cannot take its `scope` or `category` SHALL be refused before any ticket is issued, in one sentence with the field names of the tool. On lane `evidence` the sentence SHALL name the missing field. On lane `source` it SHALL name the fields to leave out and the lane that takes them.

#### Scenario: Evidence with a scope and no category

- **WHEN** an agent calls `upload_files` with lane `evidence` and `scope` and no `category`
- **THEN** the call is refused, the sentence names `category` as missing, and no ticket is issued

#### Scenario: A Source with a place

- **WHEN** an agent calls `upload_files` with lane `source`, `scope` and `category`
- **THEN** the call is refused, and the sentence names both ways out: leave the two fields out, or send lane evidence

### Requirement: One description can stand beside several uploads

`upload_files` SHALL accept one `description` beside `uploads` and SHALL give it to each upload that has none of its own. It SHALL NOT replace an upload's own description. The reply's `outcome` SHALL say for how many files the description counts, and that the upload does not store it where the call names no place. `filename`, `size_bytes`, `expected_sha256` and `import_identity` beside `uploads` SHALL stay refused, because each belongs to one file.

#### Scenario: One description for all files

- **WHEN** an agent sends several `uploads` with a scope, a category and one `description` beside them
- **THEN** every ticket carries that description, and the `outcome` says that it counts for all files

#### Scenario: One file has its own description

- **WHEN** one of the uploads has its own `description`
- **THEN** that file keeps its own, and the `outcome` says how many files take the shared one

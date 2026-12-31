## ADDED Requirements

### Requirement: An add that says nothing new is answered from its row
An append whose identity a live row has SHALL replay when every value that it sent, and its body when it sent one, equals the row's current value. Fields that it did not send, defaults of a profile among them, SHALL not count. The replay SHALL write nothing, and its outcome SHALL say that the row is already saved. The store form and the file form of a collection SHALL use the same comparison.

#### Scenario: The row got more since
- **WHEN** a client appends a row, the row gets a further field or a body, and the client sends the first append again
- **THEN** the answer is a replay that names the row as already saved, and the row keeps its version

#### Scenario: The add waited in the queue
- **WHEN** an append waits behind a busy store and the row holds every sent value when its turn comes
- **THEN** its settled outcome says that the row is already saved

### Requirement: An add compares in the form that its save would store
The comparison of an append with its row SHALL use the form in which the save would store each value. A sent null SHALL equal only a field without a value. A field that the append itself declares SHALL count as different. A retracted row SHALL never count as already saved. An effective time that the row does not hold for the sent values SHALL be named as left out.

#### Scenario: Another spelling of one value
- **WHEN** an append sends a value in another spelling that the save would store as the row's current value
- **THEN** the answer is a replay

#### Scenario: A retracted row
- **WHEN** an append sends the values of a retracted row
- **THEN** the row comes back as a new version, and the answer is not a replay

### Requirement: A differing add names the fields to correct
An append that differs from the live row with its identity SHALL refuse as an identity conflict and SHALL change nothing. The refusal SHALL name the sent fields that differ and the row's current id, and SHALL show no stored value. Its advice SHALL never tell the caller to save under another identity. A prepared append, which always creates, SHALL keep refusing.

#### Scenario: A sent value differs
- **WHEN** an append sends a value that differs from the row's current one
- **THEN** it refuses with a record identity conflict that names that field and the row's current id, and the row is unchanged

#### Scenario: One edit finishes the work
- **WHEN** a client edits the row by the id from that refusal
- **THEN** the edit commits and the collection still holds one row

### Requirement: An add confirms nothing that its caller may not see
A caller who may not read every field of the collection SHALL be refused before an append is compared with a row. A caller who reads a stored reference as a marker SHALL receive the refusal of a wrong value when the append sends the right one.

#### Scenario: A field that the caller may not see
- **WHEN** a caller who may not read one field appends a row whose identity exists, with a right or a wrong value there
- **THEN** both refusals are equal and name no field, value or row id

#### Scenario: A reference that the caller may not see
- **WHEN** a caller who reads a stored reference as a marker appends the row with the right reference and a field changed since
- **THEN** the refusal equals the one for a wrong reference

### Requirement: The add rule limits the identity conflict
Where "Idempotent append and conflict-safe update" refuses one identity with different content, it SHALL yield to "An add that says nothing new is answered from its row" when the content differs only in what the append did not send. An identical append to a Planning collection in the file form SHALL keep its refusal.

#### Scenario: Only unsent content differs
- **WHEN** an append reuses an identity and the row differs from it only in a field that the append did not send
- **THEN** the append replays and does not refuse as an identity conflict

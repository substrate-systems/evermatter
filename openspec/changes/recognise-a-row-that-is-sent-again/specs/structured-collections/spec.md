## ADDED Requirements

### Requirement: An add that says nothing new is answered from its row
An append whose identity a live row has SHALL replay when every value that it sent, and its body when it sent one, equals the row's current value. Fields that it did not send SHALL not make it differ. The replay SHALL write nothing, and its outcome SHALL say that the row is already saved. The store form and the file form of a collection SHALL use the same comparison.

#### Scenario: The row got more since
- **WHEN** a client appends a row, the row gets a further field or a body, and the client sends the first append again
- **THEN** the answer is a replay that names the row as already saved, and the row keeps its version

#### Scenario: The add waited in the queue
- **WHEN** an append waits behind a busy store and the row holds every sent value when its turn comes
- **THEN** its settled outcome says that the row is already saved

### Requirement: A replay names what its add did not send
The same thing may have moved on since, or the add may be a second real entry. The reply of a replay SHALL name the fields, and the body, that the row has and the add did not send, and how another entry is saved. A default that the profile gives both SHALL NOT be named.

#### Scenario: A loan that was returned
- **WHEN** a client appends a loan, marks the row as returned, and sends the first append again
- **THEN** the reply says that the row is already saved, names the field that marks the return, and says how a second loan is saved

### Requirement: An add needs only the row as it stands now
The comparison of an append SHALL need no trace of how its row came to be. It SHALL hold also for a row that an import brought in, a row that a person wrote in its file and a row that was edited since. The receipt of a replay on a row that no save wrote SHALL name no transition.

#### Scenario: An imported row
- **WHEN** an append sends the values of a row that came from an import, or that a person wrote in its file
- **THEN** the answer is a replay in the store form and in the file form

### Requirement: An add compares in the form that its save would store
The comparison of an append with its row SHALL use the form in which the save would store each value. A sent null SHALL equal only a field without a value. A field that the append itself declares SHALL count as different. A retracted row SHALL never count as already saved. An effective time that the row does not hold for the sent values SHALL be named as left out.

#### Scenario: Another spelling of one value
- **WHEN** an append sends a value in another spelling that the save would store as the row's current value
- **THEN** the answer is a replay

#### Scenario: A retracted row
- **WHEN** an append sends the values of a retracted row
- **THEN** the row comes back as a new version, and the answer is not a replay

### Requirement: A differing add names the fields to correct
An append that differs from the live row with its identity SHALL refuse as an identity conflict and SHALL change nothing, and SHALL declare no new field that it brings. The refusal SHALL name the sent fields that differ and the row's current id. Where the row can be read in a short time, a direct refusal SHALL show the row's values in those fields, bounded as for a refused edit, and give the call that reads a part that is not shown whole.

#### Scenario: A sent value differs
- **WHEN** an append sends a value that differs from the row's current one
- **THEN** it refuses with a record identity conflict that names that field, the row's value there and the row's current id, and the row is unchanged

#### Scenario: A new field on a row that differs
- **WHEN** an append declares a new field and its key names a row without that value
- **THEN** it refuses, and the collection has no new field

#### Scenario: A prepared append
- **WHEN** a prepared append, which means to create its row, has the key of a live row
- **THEN** it refuses, also when every value is equal

#### Scenario: One edit finishes the work
- **WHEN** a client edits the row by the id from that refusal
- **THEN** the edit commits and the collection still holds one row

### Requirement: The advice on a taken key allows a second real entry
One key can name one thing sent twice or two real things, and only the caller knows which. The advice of the refusal SHALL cover both. For the same thing, it SHALL say to edit the row by its current id. For another one, it SHALL say to save it with a value that tells the two apart, and SHALL name the key or the key's fields that carry that value. It SHALL NOT forbid a second entry.

#### Scenario: Another real entry
- **WHEN** a client follows the advice for another entry and appends it with a different value in the named key field
- **THEN** the append commits and the collection holds both rows

### Requirement: An add confirms nothing that its caller may not see
A caller who may not read every field of the collection SHALL be refused before an append is compared with a row. A caller who reads a stored reference as a marker SHALL receive the refusal of a wrong value when the append sends the right one.

#### Scenario: A field that the caller may not see
- **WHEN** a caller who may not read one field appends a row whose identity exists, with a right or a wrong value there
- **THEN** both refusals are equal and name no field, value or row id

#### Scenario: A reference that the caller may not see
- **WHEN** a caller who reads a stored reference as a marker appends the row with the right reference and a field changed since
- **THEN** the refusal equals the one for a wrong reference

### Requirement: The add rule limits the identity conflict
Where "Idempotent append and conflict-safe update" refuses one identity with different content, it SHALL yield to "An add that says nothing new is answered from its row" when the content differs only in what the append did not send. This holds for Records and Planning in both forms.

#### Scenario: Only unsent content differs
- **WHEN** an append reuses an identity and the row differs from it only in a field that the append did not send
- **THEN** the append replays and does not refuse as an identity conflict

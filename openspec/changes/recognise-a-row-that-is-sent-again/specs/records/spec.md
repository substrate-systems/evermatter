## ADDED Requirements

### Requirement: A row edit refused for its id shows the row as it is now
An update that is refused because its id is stale, or because its id is the row's permanent key, SHALL write nothing. Where the row can be read for the caller in a short time, the refusal SHALL name the row's current id and the current values of the fields that the edit sent, and of no other field. Planning items SHALL get the same refusals.

#### Scenario: The next try lands
- **WHEN** an edit is refused for a stale id or for the row's permanent key, and the caller sends the same edit with the id from the refusal
- **THEN** the edit commits without a query in between

#### Scenario: The store is busy
- **WHEN** an edit by the row's permanent key arrives while saves wait in the queue
- **THEN** it is refused at once with the row's current id and values, and nothing waits in the queue for it

### Requirement: The values on a refused row edit are bounded
The refusal of a row edit SHALL offer no ready retry, because the caller decides whether the change still fits. A shown value that is too long SHALL be cut with a mark that says so. Where the row cannot be read in time, the refusal SHALL stand without the values.

#### Scenario: A long value
- **WHEN** a field that the edit sent holds a long text
- **THEN** the refusal shows its first part and says how much was cut

### Requirement: A refused row edit shows only what its caller may read
The refusal of a row edit SHALL read the row as the caller's own query does. For a row that the caller may not read, it SHALL equal the refusal for a row that does not exist. A sent field without a value, unknown to the collection or hidden from the caller SHALL be left out of the shown values in the same way. A queued save that is refused later SHALL store no values of the row.

#### Scenario: A hidden row
- **WHEN** a caller edits by the permanent key of a row that it may not read, or by a key that no row has
- **THEN** both refusals are equal but for the key, and name no id and no value

#### Scenario: A hidden field
- **WHEN** a caller's edit by the permanent key sends a field that it may not read, or a field that no row has
- **THEN** both refusals are equal

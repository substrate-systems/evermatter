## ADDED Requirements

### Requirement: A row edit refused for its id shows the row as it is now
An update that is refused because its id is stale, or because its id is the row's permanent key, SHALL write nothing. Where the row can be read for the caller in a short time, the refusal SHALL name the row's current id and the current values of the fields that the edit sent, and of no other field. Planning items SHALL get the same refusals.

#### Scenario: The next try lands
- **WHEN** an edit of fields is refused for a stale id or for the row's permanent key, the refusal shows each of them whole, and the caller sends the same edit with the id from the refusal
- **THEN** the edit commits without a query in between

#### Scenario: The store is busy
- **WHEN** an edit by the row's permanent key that the key alone may not name, such as one of a field that changed since the row was added, arrives while saves wait in the queue
- **THEN** it is refused at once with the row's current id and values, and nothing waits in the queue for it

### Requirement: A refused row edit never leads to an unseen overwrite
The refusal SHALL say to send the edit again only when it shows whole everything that the edit would replace. The row's text SHALL count as not shown. For a part that is cut, hidden or not shown, the refusal SHALL name it and give the call that reads the row first, or ask for that read alone where the names or the call are too long. Where the row was not read, the refusal SHALL ask for a read, also of the text when the edit sent one.

#### Scenario: Another session replaced the text
- **WHEN** one session replaces a row's text, and a second session sends its own text with the id from before
- **THEN** the refusal says that the text is not shown and names the call that reads it, and that call returns the first session's text

### Requirement: The values on a refused row edit are bounded
The refusal of a row edit SHALL offer no ready retry, because the caller decides whether the change still fits. A shown value that is too long SHALL be cut with a mark that says so, and counts as not shown whole. Where the row cannot be read in time, the refusal SHALL stand without the values.

#### Scenario: A long value
- **WHEN** a field that the edit sent holds a long text
- **THEN** the refusal shows its first part and says how much was cut

### Requirement: A refused row edit shows only what its caller may read
The refusal of a row edit SHALL read the row as the caller's own query does. For a row that the caller may not read, it SHALL equal the refusal for a row that does not exist. For a restricted caller, a sent field that has no value, that the collection does not know or that is hidden SHALL be named as not shown, in one way for all three. A queued save that is refused later SHALL store no values of the row.

#### Scenario: A hidden row
- **WHEN** a caller edits by the permanent key of a row that it may not read, or by a key that no row has
- **THEN** both refusals are equal but for the key, and name no id and no value

#### Scenario: A hidden field
- **WHEN** a caller's edit by the permanent key sends a field that it may not read, or a field that no row has
- **THEN** both refusals are equal but for the name of that field

### Requirement: A row's text is edited as its fields are
An update of a record SHALL accept a text, alone or together with fields, through the typed tool and through the grouped command, in the store form and in the file form. The text SHALL replace the whole text of the row, under the same version guard and with the same entry in the row's history as a field. A collection whose storage holds no text for a row SHALL refuse a text and say so.

#### Scenario: A text alone
- **WHEN** a client sends only a new text with the row's current id
- **THEN** the row has the new text and a new version, its fields are unchanged, and its history has the edit

#### Scenario: A stale text
- **WHEN** a client sends a text with an id from before another edit of the text
- **THEN** the edit is refused as stale and the row's text is unchanged

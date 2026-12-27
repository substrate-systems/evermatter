## ADDED Requirements

### Requirement: A further occurrence of an item gets its own row
A new observation can be a further occurrence of an item whose row the natural key already names, such as a second trial or a later service. The agent SHALL keep each occurrence as its own row. It SHALL NOT overwrite the earlier row and SHALL NOT drop the new observation. It SHALL name in `add_record`'s `occurrence_by` the item fields that tell the occurrences apart, such as a date.

#### Scenario: A second occurrence gets its own row under silent capture
- **WHEN** `proactive_capture` is `silent`, a collection is keyed by part, and the user reports a second service of a part on a new date
- **THEN** one `add_record` with `occurrence_by` keeps the second service as its own row, the first row is unchanged, and the agent asks nothing

### Requirement: One save keeps a further occurrence
When an append with `occurrence_by` meets a stored row with the same key and other values in those fields, the server SHALL add the fields to the key and save the row in the same call. The key change SHALL be an automatic `rekey` with its bounds and its shape-history entry. A free key, a replay, a row that its save refuses, or a stored row with the same values SHALL change no key.

#### Scenario: The third occurrence needs no change of the key
- **WHEN** a list was rekeyed by an earlier `occurrence_by`, and the item occurs again on another date
- **THEN** the row is saved, all three rows stay, and the shape history gains no entry

#### Scenario: A row of the same date changes nothing
- **WHEN** an append with `occurrence_by` on the date holds the same key and date as a stored row, and other data
- **THEN** the server refuses it as it refuses any taken key, and the key and the rows are unchanged

#### Scenario: A bound leaves the key change to the user
- **WHEN** capture is `advisory`, or the user chose the list's key, and an append with `occurrence_by` needs a new key
- **THEN** the server saves nothing and changes nothing, and the refusal tells the agent to ask the user and to start no second list

#### Scenario: A refused new field changes no key
- **WHEN** an append carries `occurrence_by` and `new_fields`, and a bound refuses the fields
- **THEN** the row is not saved, and the key and the fields are unchanged

#### Scenario: Another writer changes the key meanwhile
- **WHEN** another call changes the list's key after an append with `occurrence_by` read it
- **THEN** the append reads the list again, saves the row, and keeps the fields that the other call put in the key

#### Scenario: The first row of a new list names its occurrence
- **WHEN** an append carries `new_collection` and `occurrence_by` on the date
- **THEN** the new list's key holds the date too, and a later occurrence is its own row

### Requirement: A further occurrence is kept when the key cannot change
Where the server refuses a new key because the list is too large for one call, is kept only in files or has a row with no value for the new key, the agent SHALL keep this and later occurrences in a list of their own whose key tells them apart. The refusal of the taken key SHALL name that way.

#### Scenario: A list too large to rekey still keeps the occurrence
- **WHEN** a list holds more rows than one call can move and a second occurrence of an item arrives
- **THEN** the occurrence is saved as its own row in a list keyed by item and date, and every earlier row is unchanged

### Requirement: A new value of the same fact updates its row
For a new value of the same fact, such as a corrected price or a changed status, the agent SHALL update the row that the key names. Telling an occurrence from a new value SHALL be the agent's judgement of meaning, never a word list.

#### Scenario: A corrected value updates the row
- **WHEN** the user corrects the price stored for an item
- **THEN** the agent updates that item's row and does not restructure the collection

### Requirement: A further occurrence follows the capture disposition
Under `advisory` capture the agent SHALL propose the change in the user's words, and under `off` it SHALL initiate no restructure.

#### Scenario: Advisory capture proposes in the user's words
- **WHEN** `proactive_capture` is `advisory` and a second occurrence needs a new key
- **THEN** the agent asks one plain question about keeping each occurrence separately, names no key or field, and changes nothing before the answer

#### Scenario: Off capture initiates no restructure
- **WHEN** `proactive_capture` is `off` and a second occurrence needs a new key
- **THEN** no restructure happens and the earlier row is unchanged

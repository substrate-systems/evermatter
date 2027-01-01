## ADDED Requirements

### Requirement: An existing note can take the place of an older one

`supersede_note` SHALL accept `by`, an existing note, in place of a title and content. One governed write SHALL mark the older note superseded with a link to the note in `by`, and add the older note to the `supersedes` of that note: one link for the first, a list from the second on. It SHALL change no text of either note. One log entry that names the older note SHALL record `why`, and so SHALL the revision history of the note in `by` when the call adds the older note to its `supersedes`.

#### Scenario: The newer answer already has a note
- **WHEN** `supersede_note` names an older note, `by` with a current note, and `why`
- **THEN** the older note is superseded and points to the note in `by`, and no new page exists
- **AND** recall serves the note in `by` as the current answer

#### Scenario: The newer note already replaced another one
- **WHEN** the note in `by` already names one older note under `supersedes`
- **THEN** it names both older notes afterwards, and each of them points to it

#### Scenario: The vault has no log
- **WHEN** a call with `by` lands in a vault without a log
- **THEN** the reply says that no log entry was written, and the revision history of the note in `by` holds `why`

#### Scenario: The caller may not write the log
- **WHEN** a call with `by` lands for a caller who may write both notes but not the log
- **THEN** the log gets no entry, as for every other write of that caller, and the revision history of the note in `by` holds `why`

#### Scenario: The reason has no place
- **WHEN** the note in `by` lists the older note already and the log takes no entry
- **THEN** the older note is replaced, and the reply says that the reason is not kept

#### Scenario: A swapped call is undone
- **WHEN** a call named the two notes the wrong way round, and `edit_note` then sets `superseded_by` to `[]` and sets the status back on one and restores `supersedes` on the other
- **THEN** the same call with the notes the right way round is accepted, and only the newer note is current

### Requirement: Only a current note takes the place of another

With `by`, `supersede_note` SHALL write nothing unless the caller can read and write both notes, the two differ, and neither is an original or a profile. The note in `by` SHALL be a compiled note with a live status. `superseded_by` SHALL be empty on both notes, except on a repeat of a call that landed. Each refusal SHALL name what to change, except as the next requirement says.

#### Scenario: The named note is not live
- **WHEN** `by` names a note that is archived, a draft or replaced
- **THEN** the call is refused and both notes keep their bytes

#### Scenario: A live note still names a successor
- **WHEN** either note was set back to a live status while its `superseded_by` still names a note that the caller may see
- **THEN** the call is refused, both notes keep their bytes, and the refusal says to clear `superseded_by` first

#### Scenario: One of the two is a profile
- **WHEN** the older note or the note in `by` is a profile
- **THEN** the call is refused, and the refusal names `edit_note` and `create_note`

#### Scenario: The caller can read but not write the newer note
- **WHEN** `by` names a note in a folder that is read-only for the caller
- **THEN** the call is refused and the older note keeps its bytes

### Requirement: A refusal names a successor only to a caller who may see it

When the note in `by` was itself replaced, the refusal SHALL name the current note at the end of its chain if the caller may be served every page on that chain. Otherwise, and when either note links to a successor that the caller may not see, the refusal SHALL say only that the note is not current.

#### Scenario: The caller may see the whole chain
- **WHEN** `by` names a note that a third note replaced, and the caller may be served both
- **THEN** the refusal names the third note as the one to send

#### Scenario: A page on the chain is withheld
- **WHEN** `by` names a replaced note, and one page on its chain is withheld from the caller
- **THEN** the refusal says that the note is not current, and names no page and no link

### Requirement: A replacement by an existing note takes no field of a new note

Beside `by`, `supersede_note` SHALL take only `note`, `why`, `preview` and `detail`, and SHALL refuse any other field by its name. Null, blank text and an empty list or object SHALL count as not sent. Without `by`, it SHALL refuse a call that lacks a title or content, and name every missing field. With `preview`, it SHALL run every check of the call, report both changes and write nothing.

#### Scenario: The call also carries a text
- **WHEN** a call holds `by` and `content`
- **THEN** it is refused, and the refusal says to send one of them

#### Scenario: A client fills the unused fields with empty values
- **WHEN** a call holds `by`, and its other declared fields are null, blank or empty
- **THEN** the call runs as if those fields were absent

#### Scenario: A preview writes nothing
- **WHEN** a call with `by` and `preview` passes every check
- **THEN** the reply says which note would be replaced and by which
- **AND** no page, log entry or revision changes

#### Scenario: A preview refuses what the call refuses
- **WHEN** a call with `by` would be refused
- **THEN** the same call with `preview` gets the same refusal, also when the log cannot be read

### Requirement: `by` names the newer note exactly

`by` SHALL be a path, a memory reference or a short id. In every state of the store, and with `preview`, the service SHALL refuse any other name with `AMBIGUOUS_REFERENCE`, and SHALL give the reference of the note that has the name now. It SHALL NOT keep that call. A name that names no note, several, or one withheld from the caller SHALL get the refusal of a missing or an ambiguous name.

#### Scenario: A title on an idle store
- **WHEN** `by` holds the title or the bare file name of a current note
- **THEN** the call is refused with the reference of that note, and nothing is written or kept
- **AND** the same call with that reference links that note

#### Scenario: An earlier save of the same title is open
- **WHEN** a save that will write a second note with the title in `by` is open, whether the call would queue or be answered at once
- **THEN** the call is refused as on an idle store, and the older note keeps its bytes

#### Scenario: A redeem sends a title
- **WHEN** a redeem sends a title as `by` among its overrides
- **THEN** it is refused in the same way, and the kept save can still be redeemed

#### Scenario: The caller may not see the newer note
- **WHEN** `by` holds the title or the path of a note that is withheld from the caller
- **THEN** the call gets the words that an unknown name gets

### Requirement: The newer note is the one that `by` named when the call arrived

Before any wait, the service SHALL look `by` up with the caller's access and carry the note's memory reference in place of a path or a short id. A note without an id that is its own alone SHALL be carried by its path. A path that names no note on arrival SHALL NOT link a note with an id of its own that takes it later. `by` is the one page parameter that takes no title, against the general rule in `command-surface`. A refusal after a wait SHALL NOT name the note by its bare reference alone.

#### Scenario: Another note takes the path while the call waits
- **WHEN** the note in `by` moves during the wait, in the call or in the queue, and another note takes its former path
- **THEN** the call links the note that `by` named on arrival, and the other note keeps its bytes

#### Scenario: Another note takes the path before a kept save is redeemed
- **WHEN** a refused call with `by` was kept, another note took the path, and the kept save is redeemed
- **THEN** the redeem links the note that `by` named when the call arrived

#### Scenario: A redeem names another note
- **WHEN** a redeem sends `by` among its overrides
- **THEN** it links the note that this value names at the redeem

#### Scenario: The note is gone after the wait
- **WHEN** the note in `by` was deleted while the call waited
- **THEN** the call is refused, the older note keeps its bytes, and the refusal says that the newer note is not there any more

#### Scenario: The path named no note on arrival
- **WHEN** the path in `by` named no note on arrival, and names one when the call runs
- **THEN** the call is refused, both notes keep their bytes, and the refusal gives the value of `by` to send again

### Requirement: A waiting replacement judges both notes again

Before a call with `by` is queued, the note in `by` SHALL pass the checks that the older note passes there: the reserved path, the form of the name, and a missing or append-only page. When a queued call is replayed, both notes SHALL be judged again as they then stand.

#### Scenario: A reserved path is refused before queueing
- **WHEN** the store is busy and `by` names a reserved path
- **THEN** the call is refused at once, and nothing is queued

#### Scenario: The newer note was replaced while the call waited
- **WHEN** a queued call is replayed after a third note replaced the note in `by`
- **THEN** the call is refused, and the older note keeps its bytes

#### Scenario: An earlier edit of the older note still waits
- **WHEN** an edit of the older note is queued, and a call with `by` for that note is queued behind it
- **THEN** the edit lands first, and then the replacement

## ADDED Requirements

### Requirement: The file check counts documents that the conversation wrote itself

On Claude Code, the file check SHALL also count a document that the main conversation's own `Bash`, `Write` or `Edit` calls name and that no report names. One call SHALL give its folder and its name, and it SHALL have been created after the first call that named it began. An older file that a Stop finds there SHALL end the wait for it. Its extension SHALL be on a closed list of document formats. The temporary folder SHALL stay out, and the exclusions of the file check SHALL hold.

#### Scenario: A result is written through a folder variable

- **WHEN** a command sets a variable to a plain folder and writes `RESULT.md` into it, and the reply gives no file name
- **THEN** the file check names that document

#### Scenario: A result is written into a relative or a home folder

- **WHEN** a command writes a document below the working directory after a `cd`, or below `~` or `$HOME`
- **THEN** the file check names that document

#### Scenario: Another conversation uses the same folder

- **WHEN** a document appears in a folder that this conversation's calls name, and none of its calls gives the document's file name
- **THEN** the check does not name it

#### Scenario: A command only reads a document

- **WHEN** a call names a document that was created before
- **THEN** the check does not name it for that call, also when somebody replaces the document after a Stop

#### Scenario: A background command writes the document later

- **WHEN** a call names a document that does not exist yet, a Stop passes, and the document is created afterwards
- **THEN** a later Stop names it, without another call that names it

#### Scenario: The creation time is unknown

- **WHEN** the file system gives no creation time, and the document last changed after the first call that named it began
- **THEN** the document counts

### Requirement: Reported documents stand first in the reminder

The reminder SHALL list the documents that a report names, then other files of reports, then the conversation's own documents. The text SHALL ask to keep only finished results of the latter. What it asks for the files that a report names SHALL stay the same when an own document joins them. An own document SHALL count as named only when its name stands in the reminder. It SHALL be named a third time only when its content changed after the second.

#### Scenario: One report among many scripts

- **WHEN** a helper names many scripts and data files, and one report among them
- **THEN** the reminder gives the report's name before the others

#### Scenario: A reported data file beside an own document

- **WHEN** one reminder lists a data file that a helper names and a document that the conversation wrote itself
- **THEN** the text still asks to keep each file that the work rests on
- **AND** it asks to keep only finished results of the assistant's own documents

#### Scenario: A helper's report beside newer notes

- **WHEN** a helper names a report, and the conversation wrote newer notes in several other folders
- **THEN** the reminder gives the helper's report before the notes

#### Scenario: A draft becomes the result

- **WHEN** a document of the conversation was named twice and not kept, and its content changes afterwards
- **THEN** the check names it once more, and not again after further changes

#### Scenario: Nothing changed

- **WHEN** a document of the conversation was named twice and not kept, and its content stays the same
- **THEN** no later Stop names it

### Requirement: Own documents keep a pace and hold back no report

When no other reminder continues the turn, an own document SHALL wait one cooldown after an own document or a file of the reply was named. It SHALL NOT make a file of a report wait or go unnamed. A former own document that a report names SHALL count as a new file once its content differs from the content that was named.

#### Scenario: A call with many words on a slow drive

- **WHEN** the own calls hold more words than one look can try as folders, and the reply names a new file
- **THEN** the reminder at that Stop names the file of the reply
- **AND** later Stops go on with the own calls where the look ended

#### Scenario: An own document on a drive that does not answer

- **WHEN** a look-up for an own document does not come back in time, and the reply names a new file
- **THEN** the reminder at that Stop names the file of the reply
- **AND** the next Stops do not wait for that drive again for ten minutes
- **AND** the next look goes on after the look-ups that came back, and an answer that comes late changes nothing in the list

#### Scenario: A data file beside many notes

- **WHEN** the reply names a data file, and the conversation wrote more new notes than a reminder can show
- **THEN** the reminder gives the name of the data file

#### Scenario: Many notes in one cooldown

- **WHEN** the assistant writes one document in each of several turns within one cooldown
- **THEN** the first Stop names the first document, and the first Stop after the cooldown names the others

#### Scenario: A report names a former draft

- **WHEN** a document of the conversation was named as a draft and not kept, its content changes, and then the reply or a helper names it
- **THEN** the check names it as it names any reported file, also when it was named three times before

#### Scenario: A result right after a note

- **WHEN** a note of the conversation was named a moment ago, and the reply names a new result
- **THEN** the check names the result without a wait

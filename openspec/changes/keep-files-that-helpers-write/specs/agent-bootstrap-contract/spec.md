## ADDED Requirements

### Requirement: An upload ticket is not a save

A client hook SHALL count a file as kept only when a reply proves it: a stored file's row with its SHA-256, or an answer that carries the ticket's `status` and names the saved page. A reply that only issues an upload ticket SHALL NOT count as a write to the knowledge base, for the file check and for the capture reminder.

#### Scenario: A ticket without a send

- **WHEN** a turn lands work, and its only Evermatter call is a `save_source` with `upload` whose reply issues a ticket, and nothing is sent
- **THEN** the capture reminder fires as it does for a turn without a save

#### Scenario: The upload block printed that the file is saved

- **WHEN** the turn also ran the upload block, and its output holds the ticket's `status` with the `ref` of the saved page
- **THEN** the turn counts as a write and that file counts as kept

#### Scenario: The file is only held

- **WHEN** the output of the upload block holds the ticket's `status` and names no saved page
- **THEN** the turn does not count as a write and that file does not count as kept

### Requirement: The Stop hook learns of files from reports

On Claude Code, at the levels `balanced` and `maximal`, the Stop hook SHALL look for files that this session's work produced and that are not proven kept. It SHALL learn of them from the last message of each helper or workflow helper that finished since the last look, and from the reply of the main conversation. It SHALL NOT depend on which tool wrote a file or carried a report. While the client reports a running helper or workflow, the hook SHALL send no file check.

#### Scenario: Helpers wrote reports and the conclusions were saved

- **WHEN** two helpers write reports with shell commands into a plain folder, name them in their last messages, and the main conversation saves its conclusions in the same turn
- **THEN** the Stop hook names the report files in one reminder

#### Scenario: A workflow helper reports through a fixed output shape

- **WHEN** a workflow helper ends with a tool call whose input holds the path of the file that it wrote
- **THEN** that file counts like a file named in a text report

#### Scenario: Helpers still run

- **WHEN** the main conversation stops while the client reports a running helper
- **THEN** the hook sends no file check, and a Stop after the last helper finished covers the files of all of them

#### Scenario: The level is off or light

- **WHEN** the involvement level is `off` or `light`
- **THEN** the hook sends no file check

### Requirement: The file check counts files by structure

A file that a report names SHALL count when it is regular, not empty and within the size limit, has no hidden part in its path, changed after that helper started or, for the main reply, since the last look, and lies outside every git working tree. A file in the same folder with the same file name extension SHALL count under the same tests. The hook SHALL NOT use a list of topic words or file types.

#### Scenario: A report names one file of several

- **WHEN** a helper writes three Markdown files and one script into a folder and its report names one of the Markdown files
- **THEN** the reminder covers the three Markdown files and not the script

#### Scenario: Project files are left alone

- **WHEN** a helper adds a file inside a git working tree and names it in its report
- **THEN** the hook does not name it

#### Scenario: An input is not a result

- **WHEN** a helper's report names a file that last changed before the helper started
- **THEN** the hook does not name it

### Requirement: The file check is one short reminder with a full list

The reminder SHALL give folders, counts, a bounded number of quoted names, and the path of one private file of the session that lists every file it covers. It SHALL say that `saving_without_asking` governs the saves, what to skip, that a cited outside source is kept too, and that the user is told which files could not be kept. Its text SHALL have byte ceilings that a test asserts. Only files that the list holds SHALL count as named.

#### Scenario: Many files stay one short reminder

- **WHEN** helpers wrote a hundred reports into one folder
- **THEN** the reminder gives the folder, the count, at most eight names and the path of the list, and the list holds all hundred

#### Scenario: A file name cannot add a line

- **WHEN** a file name holds a quote or a line break
- **THEN** the reminder and the list show the name quoted and without control characters

### Requirement: The file check names a file at most twice

The check SHALL name a file that is not proven kept once more at a later Stop, and SHALL NOT name it a third time. The limit SHALL hold for a path whose bytes change and for the same bytes under another path. A file that is proven kept SHALL NOT be named. A save in the turn, a missing landing and the cooldown SHALL NOT silence the check. One Stop SHALL continue the turn at most once, and a continued Stop SHALL send nothing.

#### Scenario: A save was refused

- **WHEN** a reminder named a report and the save of it was refused
- **THEN** a later Stop names that report once more, and no Stop after that does

#### Scenario: A log keeps changing

- **WHEN** a helper's report names a log that a running program changes between all Stops
- **THEN** the check names it at two Stops at most

#### Scenario: A saved file is not named

- **WHEN** a receipt in the transcript carries the SHA-256 of a report
- **THEN** the hook does not name that report

#### Scenario: Two checks are due

- **WHEN** a Stop finds unsaved report files and the capture reminder is due too
- **THEN** one continuation carries both texts

### Requirement: The file check stays local and bounded

The hook SHALL call no service for the file check. It SHALL look for proofs at every Stop, in all rows that the transcripts gained since its last look. It SHALL bound the time that it spends and SHALL continue an unfinished look at the next Stop. A missing or unreadable transcript, or a list that cannot be written, SHALL give no file check and no error.

#### Scenario: The time limit ends a look

- **WHEN** the time limit ends a look before all helper transcripts were read
- **THEN** the next Stop reads the remaining ones

#### Scenario: A file is saved while another helper runs

- **WHEN** a report is saved at a Stop where another helper still runs, and many rows follow before the last helper finishes
- **THEN** the hook does not name that report

#### Scenario: The list cannot be written

- **WHEN** the hook cannot store which files it is about to name
- **THEN** it sends no file check, so that none can repeat without end

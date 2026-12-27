## ADDED Requirements

### Requirement: An upload ticket is not a save

A client hook SHALL count a file as kept only when a reply proves it: a stored file's row with its SHA-256, or an answer that carries the ticket's `status` and names the saved page. A reply that only issues an upload ticket SHALL NOT count as a write to the knowledge base, for the file check and for the capture reminder.

#### Scenario: A ticket without a send

- **WHEN** a turn lands work, and its only Evermatter call is a `save_source` with `upload` whose reply issues a ticket, and nothing is sent
- **THEN** the capture reminder fires as it does for a turn without a save

#### Scenario: The upload block printed that the file is saved

- **WHEN** the turn also ran the upload block, and its output holds the ticket's `status` with the `ref` of the saved page
- **THEN** the turn counts as a write and that file counts as kept

#### Scenario: Evidence was sent with upload_files

- **WHEN** the turn ran the upload block of an `upload_files` call for evidence, and its output holds a row with `stored_path` and `hash` and no ticket `status`
- **THEN** the turn counts as a write and the file with that SHA-256 counts as kept

#### Scenario: The file is only held

- **WHEN** the output of the upload block holds the ticket's `status` and names no saved page
- **THEN** the turn does not count as a write and that file does not count as kept

### Requirement: The Stop hook learns of files from reports

On Claude Code outside headless runs, at the levels `balanced` and `maximal`, the Stop hook SHALL look for files that this session's work produced and that are not proven kept. It SHALL learn of them from the last message of each helper or workflow helper that finished since the last look, and from the reply of the main conversation. It SHALL NOT depend on which tool wrote a file or carried a report. While the client reports a running helper or workflow, the hook SHALL send no file check.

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

A file that a report names SHALL count when it is regular, not empty and within the size limit, changed after that helper or, for the main reply, the session started, and really lies outside hidden folders and git working trees. A file beside one that a helper's report names, with the same extension, SHALL count too, but none beside a file that only the main reply names. The hook SHALL NOT look at a network or device path, and SHALL NOT judge a named file by topic words or its type.

#### Scenario: A report names one file of several

- **WHEN** a helper writes three Markdown files and one script into a folder and its report names one of the Markdown files
- **THEN** the reminder covers the three Markdown files and not the script

#### Scenario: Project files are left alone

- **WHEN** a helper adds a file inside a git working tree and names it in its report
- **THEN** the hook does not name it

#### Scenario: A link leads into a project

- **WHEN** a report names a file through a linked folder whose real place is inside a git working tree
- **THEN** the hook does not name it

#### Scenario: A report names a network path

- **WHEN** a report names a path that starts with two slashes or two backslashes
- **THEN** the hook makes no file system call for that path

#### Scenario: The reply names an earlier report

- **WHEN** the main conversation wrote a report, a Stop passed, and a later reply names that report for the first time
- **THEN** the hook names it

#### Scenario: An input is not a result

- **WHEN** a helper's report names a file that last changed before the helper started
- **THEN** the hook does not name it

### Requirement: The file check leaves out shown and older files

In the main reply, a path inside a fenced code block SHALL NOT count unless it stands alone on its line, without a space or as a full path. A code block in a list item or a quotation SHALL end at its closing line, at any indentation. One that never closes SHALL hide no path. A helper's report SHALL be read whole. In every report, a file that was created before the session started SHALL NOT count. A file whose creation time is unknown or cannot be read SHALL count.

#### Scenario: The main reply names one file of several

- **WHEN** the main conversation names a report that it wrote, and another changed file of the same type lies beside it that no report names
- **THEN** the hook names the report and not the other file

#### Scenario: The main reply gives a bare name and its folder

- **WHEN** the main reply gives the bare name of a report and, elsewhere in the text, the folder that holds it
- **THEN** the hook names that report

#### Scenario: The main reply only shows a file

- **WHEN** the main reply holds a path only inside a longer line of a fenced code block, such as a command
- **THEN** the hook does not name that file

#### Scenario: The main reply lists its reports in a code block

- **WHEN** the main reply lists the paths of reports in a fenced code block, each alone on its line
- **THEN** the hook names those reports

#### Scenario: A report follows a code block in a list

- **WHEN** the main reply shows a code block in a list item and names a report after it
- **THEN** the hook names that report

#### Scenario: The main reply names a file in inline backticks

- **WHEN** the main reply holds the path of a report in inline backticks
- **THEN** the hook names that report

#### Scenario: A helper lists its files in a fence

- **WHEN** a helper's report lists the files that it wrote inside a fenced code block
- **THEN** the hook names those files

#### Scenario: The session added to an older file

- **WHEN** the main reply or a helper's report names a file that was created before the session started and changed during it
- **THEN** the hook does not name it

#### Scenario: An editing tool replaced an older file

- **WHEN** a tool saved an older file as a new file under the old name, so that the file system gives it a new creation time
- **THEN** the hook can name it, because its creation time does not show its age

#### Scenario: The creation time is unknown

- **WHEN** a report names a file that changed during the work, and its creation time is missing or the call for it fails
- **THEN** the hook names it

### Requirement: The file check is one short reminder with a full list

The reminder SHALL give folders, counts, a bounded number of quoted names, and the path of one private file of the session that lists every file it covers. It SHALL say that `saving_without_asking` governs the saves, what to skip, that a cited outside source is kept too, and that the user is told which files could not be kept. Its text SHALL have byte ceilings that a test asserts. Only files that the list holds SHALL count as named.

#### Scenario: Many files stay one short reminder

- **WHEN** helpers wrote a hundred reports into one folder
- **THEN** the reminder gives the folder, the count, at most eight names and the path of the list, and the list holds all hundred

#### Scenario: A file name cannot add a line

- **WHEN** a file name holds a quote or a line break
- **THEN** the reminder and the list show the name quoted and without control characters

### Requirement: The file check names a file at most twice

The check SHALL name a file that is not proven kept once more at a later Stop. It SHALL NOT name one that a report names a third time, except a changed document that the conversation wrote itself. The limit SHALL hold for a path whose bytes change and for the same bytes under another path. A file that is proven kept SHALL NOT be named. A save in the turn and a missing landing SHALL NOT silence the check. One Stop SHALL continue the turn at most once, and a continued Stop SHALL send nothing.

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

### Requirement: Files that only the reply names keep a pace

Files that only the main reply names SHALL continue a turn at most once per cooldown of the capture reminder. Those that wait SHALL be named together at the first Stop after it, or with a capture reminder or an episode ask that continues a turn before. Files that a helper's report names SHALL NOT wait for a cooldown.

#### Scenario: Each reply names a new file

- **WHEN** the assistant writes one file in a plain folder and names it in each of several replies within one cooldown
- **THEN** the first Stop names the first file, the other Stops end the turn, and the first Stop after the cooldown names the files that waited

### Requirement: The file check stays local and bounded

The hook SHALL call no service for the file check. Outside headless runs it SHALL look for proofs at every Stop, in all rows that the transcripts gained since its last look. It SHALL bound its time, and no older reminder SHALL wait beyond that bound. An unfinished look, also one that was killed, SHALL continue at the next Stop. A missing or unreadable transcript, or a list that cannot be written, SHALL give no file check and no error.

#### Scenario: The time limit ends a look

- **WHEN** the time limit ends a look before all helper transcripts were read
- **THEN** the hook names no file yet, and the next Stop reads the remaining ones

#### Scenario: A capture reminder is due in a very large session

- **WHEN** the capture reminder is due and the file check cannot finish in its time
- **THEN** the capture reminder arrives at that Stop

#### Scenario: The client ends the hook during a look

- **WHEN** the client ends the process while it reads a large transcript
- **THEN** the next Stop goes on from the progress that was saved

#### Scenario: A file is saved while another helper runs

- **WHEN** a report is saved at a Stop where another helper still runs, and many rows follow before the last helper finishes
- **THEN** the hook does not name that report

#### Scenario: The list cannot be written

- **WHEN** the hook cannot store which files it is about to name
- **THEN** it sends no file check, so that none can repeat without end

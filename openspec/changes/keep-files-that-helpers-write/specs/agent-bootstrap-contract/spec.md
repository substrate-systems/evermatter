## ADDED Requirements

### Requirement: The Stop hook learns of files from reports

On Claude Code, at the levels `balanced` and `maximal`, the Stop hook SHALL check for files that this session's work produced and that no save names. It SHALL learn of them from reports: the last assistant message of each helper or workflow helper that finished since the last look, and the reply of the main conversation. It SHALL NOT depend on which tool wrote a file or carried a report. While the client reports a running helper or workflow, the check SHALL wait.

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

A file that a report names SHALL count when it is regular, visible, not empty and within the size limit, changed after that helper started or, for the main reply, since the last look, and lies outside every git working tree and the client's own configuration folder. A file in the same folder with the same file name extension SHALL count under the same tests. The hook SHALL NOT use a list of topic words or file types.

#### Scenario: A report names one file of several

- **WHEN** a helper writes three Markdown files and one script into a folder and its report names one of the Markdown files
- **THEN** the reminder covers the three Markdown files and not the script

#### Scenario: Project files are left alone

- **WHEN** a helper adds a file inside a git working tree and names it in its report
- **THEN** the hook does not name it

#### Scenario: An input is not a result

- **WHEN** a helper's report names a file that last changed before the helper started
- **THEN** the hook does not name it

### Requirement: The file check is one short reminder

The reminder SHALL give folders, counts and a bounded number of quoted file names. It SHALL say that `saving_without_asking` governs the saves, that scratch and program code are skipped, that an outside source which a conclusion cites is kept too, and that the user is told which files could not be kept. Its fixed text and its list SHALL each have a byte ceiling that a test asserts.

#### Scenario: Many files stay one short reminder

- **WHEN** helpers wrote a hundred reports into one folder
- **THEN** the reminder gives the folder, the count and at most eight names, within its byte ceilings

#### Scenario: A file name cannot add a line

- **WHEN** a file name holds a quote or a line break
- **THEN** the reminder shows the name quoted and without control characters

### Requirement: The file check names the same bytes once

The check SHALL name the same bytes at most once in a session, and SHALL NOT name a file whose path or SHA-256 a successful save in the turn carries. It SHALL be separate from the capture reminder: a save in the turn, a missing landing and the cooldown SHALL NOT silence it, and it SHALL NOT change when the capture reminder or the episode ask fires. One Stop SHALL continue the turn at most once, and a continued Stop SHALL send nothing.

#### Scenario: Files are named once

- **WHEN** a reminder named a file, and a later Stop finds the same bytes at the same path or at another one
- **THEN** the hook does not name it again

#### Scenario: A saved file is not named

- **WHEN** a successful save in the turn carries the path or the SHA-256 of a report
- **THEN** the hook does not name that report

#### Scenario: Two checks are due

- **WHEN** a Stop finds unsaved report files and the capture reminder is due too
- **THEN** one continuation carries both texts

### Requirement: The file check stays local and bounded

The hook SHALL call no service for the file check. It SHALL bound the transcripts, the bytes and the time that it spends, and SHALL continue an unfinished look at the next Stop. A missing or unreadable transcript, or state that cannot be written, SHALL give no reminder and no error.

#### Scenario: The time limit ends a look

- **WHEN** the time limit ends a look before all helper transcripts were read
- **THEN** the next Stop reads the remaining ones

#### Scenario: State cannot be written

- **WHEN** the hook cannot store which files it is about to name
- **THEN** it sends no file check, so that none can repeat

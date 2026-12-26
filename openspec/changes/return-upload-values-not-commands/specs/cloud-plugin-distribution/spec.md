## ADDED Requirements

### Requirement: The upload block ships in every edition

Every edition of the plugin except the listed Claude edition SHALL carry the same filled upload block that the packaging step builds. It SHALL carry it as skill text in a fenced code block of a Markdown file, which the skill tells the agent to copy to a private file.

#### Scenario: An unlisted edition carries the block as text

- **WHEN** an edition other than the listed Claude edition is built
- **THEN** a `.md` file holds the filled block, and the run command checks its digest

### Requirement: The listed Claude edition ships no uploader

The listed Claude edition SHALL carry no upload block, no script, no shell command and no upload ticket or environment variable to use. The requirements on the upload block, its private copy and its digest do not cover this edition. Its `references/upload-block.md` SHALL keep that name, because server replies name it, and SHALL say how a file is kept instead.

#### Scenario: A reply carries upload values

- **WHEN** a server reply carries `send` values and names the upload-block reference
- **THEN** the reference says that nothing was kept, that the agent must not use the values, and which route keeps the file

### Requirement: The listed Claude edition keeps a file without an uploader

The skills of the listed Claude edition SHALL keep text in the save call itself and an attached file through its handle. For every other file they SHALL tell the agent to say that the file is not kept yet, and to give the person the Home link from the import handoff. They SHALL tell the agent never to open an upload.

#### Scenario: The client gives no handle for a binary file

- **WHEN** a person asks to keep a binary file and the client holds no handle for it
- **THEN** the edition's text tells the agent to say that the file is not kept yet, and to give the person their Home link

### Requirement: The listed Claude edition installs nothing

The listed Claude edition SHALL name no package install, package launcher or plugin install, pinned or not, and the build SHALL fail and name the file when a known install command appears. It SHALL send a person's import to their signed-in Home page. It SHALL leave out the routes that depend on an install.

#### Scenario: A pinned launcher in the listed edition

- **WHEN** a document of the listed Claude edition names `uvx evermatter@<release>`
- **THEN** the build fails and names the file

#### Scenario: A person asks to import a folder

- **WHEN** the agent follows the listed edition's import text
- **THEN** it gives the person the Home link from the import handoff, and runs no command

### Requirement: The listed Claude edition carries its own rules

The skills of the listed Claude edition SHALL hold their operating rules themselves. They SHALL NOT tell the agent to read a rule from the server, also not when a skill or a reference is missing, and SHALL NOT name a command of a program that the edition does not ship. A rule on when to save or how to judge SHALL stand in the skills, also when a reply repeats it.

#### Scenario: A reference cannot be read

- **WHEN** the agent cannot read a reference that a write needs
- **THEN** the skill tells it not to improvise the write, and names no server call that replaces the reference

### Requirement: The build refuses the listed Claude edition's barred text

The build SHALL fail and name the file when a file of the listed Claude edition holds a known install command, a shell command, an environment variable or a credential to pass on. It SHALL also fail when the file names a command of a program that the edition does not ship, or holds a known phrasing that sends the agent to a reply for a rule.

#### Scenario: A document brings back a shell command

- **WHEN** a document of the edition holds a fenced `sh` example or a value of an upload ticket to pass on
- **THEN** the build fails and names the file

#### Scenario: Ordinary prose names a token

- **WHEN** a document of the edition speaks of a `continuity` token or of a train ticket
- **THEN** the build admits it

### Requirement: The build admits only known files to the listed Claude edition

The build SHALL fail and name the file when a file of the listed Claude edition stands outside the edition's closed list of places, or is not UTF-8 text or the edition's PNG icon. It SHALL also fail when the text files together are larger than the directory's limit.

#### Scenario: A script comes back

- **WHEN** a script stands anywhere in the listed Claude edition
- **THEN** the build fails and names the file

### Requirement: The listed Claude edition takes only state from the server

The skills of the listed Claude edition SHALL name `read_instructions` only as a call for one operation's fields, for the session's settings or for diagnostics, and the build SHALL fail on any other mention. They SHALL tell the agent to follow the skill, within the person's settings, where a server reply words a rule differently.

#### Scenario: The server is on another release

- **WHEN** the session reply carries operating rules because the skill is from another release
- **THEN** the skill tells the agent to use the reply's settings and to follow the skill's own rules

#### Scenario: A document brings back the call without arguments

- **WHEN** a document of the edition names `read_instructions()`
- **THEN** the build fails and names the file

### Requirement: The listed Claude edition copies setting-dependent rules for each setting

A rule that depends on the person's capture setting SHALL stand in the listed Claude edition once for each setting, with the instruction to apply the one in force.

#### Scenario: A person chose to be asked first

- **WHEN** `proactive_capture` is `advisory` and a write lists a name with no page
- **THEN** the edition's text tells the agent to offer the save and stop, not to create the page

### Requirement: The listed Claude edition says what it does

The readme of the listed Claude edition SHALL say what the plugin runs, reads, sends and writes on the person's machine, and when it does so without being asked. Its skills SHALL describe a method that the person saved as the person's own preferences, used within the current request.

#### Scenario: A reviewer compares the readme with the files

- **WHEN** a reviewer reads the readme's account of what the plugin runs
- **THEN** it says that the plugin runs nothing, and no file of the edition is a script or a hook

### Requirement: Every Claude edition passes the mutable-install lint

The mutable-install lint that the OpenAI edition runs SHALL also run on every Claude edition. A document that names an unpinned `uvx evermatter`, an unpinned `pip install evermatter` or a floating tag SHALL fail the build and name the file. The pinned spellings `evermatter@<release>` and `evermatter==<release>` SHALL pass. The scaffold leak test SHALL run on every edition as well.

#### Scenario: An unpinned install in a Claude edition

- **WHEN** a Claude edition's document names `uvx evermatter` with no release
- **THEN** the build fails and names the file

#### Scenario: A pinned install

- **WHEN** a Claude edition's document names `uvx evermatter@<release>` with the real release
- **THEN** the lint passes

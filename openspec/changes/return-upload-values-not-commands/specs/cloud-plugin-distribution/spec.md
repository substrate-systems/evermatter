## ADDED Requirements

### Requirement: The upload block ships in every edition

Every edition of the plugin SHALL carry the same filled upload block that the packaging step builds. The listed Claude edition SHALL carry it as one script file, `scripts/upload-block.sh` in the core skill, and SHALL tell the agent to run that file in place and never to copy or write it. Every other edition SHALL carry it as skill text in a fenced code block of a Markdown file, which the skill tells the agent to copy to a private file. The requirements on the private copy and its digest cover those editions only.

#### Scenario: The listed edition carries the block as a script

- **WHEN** the listed Claude edition is built
- **THEN** `scripts/upload-block.sh` holds the filled block, no Markdown file holds it, and the edition carries no other script

#### Scenario: The script sends a file

- **WHEN** the agent runs the script with the reply's address and ticket and a file's path
- **THEN** it behaves as the block of every other edition does, and writes no copy of itself

### Requirement: The listed Claude edition installs nothing

The listed Claude edition SHALL name no package install, package launcher or plugin install, pinned or not, and the build SHALL fail and name the file when one appears. It SHALL send a person's import to their signed-in Home page. It SHALL leave out the routes that depend on an install.

#### Scenario: A pinned launcher in the listed edition

- **WHEN** a document of the listed Claude edition names `uvx evermatter@<release>`
- **THEN** the build fails and names the file

#### Scenario: A person asks to import a folder

- **WHEN** the agent follows the listed edition's import text
- **THEN** it gives the person the Home link from the import handoff, and runs no command

### Requirement: The listed Claude edition carries its own rules

The skills of the listed Claude edition SHALL hold their operating rules themselves. They SHALL NOT tell the agent to read those rules from the server when a skill or a reference is missing. They MAY call `read_instructions` for the person's saved settings, the connection's capabilities and an operation's fields. They SHALL describe a method that the person saved as the person's own preferences, used within the current request. The edition's readme SHALL say what the plugin runs, reads, sends and writes on the person's machine.

#### Scenario: A reference cannot be read

- **WHEN** the agent cannot read a reference that a write needs
- **THEN** the skill tells it not to improvise the write, and names no server call that replaces the reference

### Requirement: Every Claude edition passes the mutable-install lint

The mutable-install lint that the OpenAI edition runs SHALL also run on every Claude edition. A document that names an unpinned `uvx evermatter`, an unpinned `pip install evermatter` or a floating tag SHALL fail the build and name the file. The pinned spellings `evermatter@<release>` and `evermatter==<release>` SHALL pass. The scaffold leak test SHALL run on every edition as well.

#### Scenario: An unpinned install in a Claude edition

- **WHEN** a Claude edition's document names `uvx evermatter` with no release
- **THEN** the build fails and names the file

#### Scenario: A pinned install

- **WHEN** a Claude edition's document names `uvx evermatter@<release>` with the real release
- **THEN** the lint passes

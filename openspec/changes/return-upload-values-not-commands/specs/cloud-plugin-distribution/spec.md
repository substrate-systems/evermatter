## ADDED Requirements

### Requirement: The upload block ships as skill text in every edition

Every edition of the plugin SHALL carry the upload block as skill text in a fenced code block of a Markdown file, which the skill tells the agent to copy to a private file. The listed Claude edition SHALL carry no script file for it. Each edition SHALL carry the same filled block that the packaging step builds.

#### Scenario: The listed edition carries the block as text

- **WHEN** the listed Claude edition is built
- **THEN** it holds the block in a `.md` file and no script file, and its file types stay within the set the directory admits

### Requirement: Every Claude edition passes the mutable-install lint

The mutable-install lint that the OpenAI edition runs SHALL also run on every Claude edition. A document that names an unpinned `uvx evermatter`, an unpinned `pip install evermatter` or a floating tag SHALL fail the build and name the file. The pinned spellings `evermatter@<release>` and `evermatter==<release>` SHALL pass. The scaffold leak test SHALL run on every edition as well.

#### Scenario: An unpinned install in a Claude edition

- **WHEN** a Claude edition's document names `uvx evermatter` with no release
- **THEN** the build fails and names the file

#### Scenario: A pinned install

- **WHEN** a Claude edition's document names `uvx evermatter@<release>` with the real release
- **THEN** the lint passes

## ADDED Requirements

### Requirement: A skill's files open by their skill address
A page read SHALL take `skill://<name>/<path>` for a file of a live skill the caller sees, and `skill://<name>` for its page, and answer as for that vault path. A write SHALL NOT take it. A served `SKILL.md` with files SHALL say a page read opens them.

#### Scenario: A helper with no resource tool reads a reference file
- **WHEN** the skill `plan-a-trip` holds `references/checklist.md` and an agent calls `read_page` with `skill://plan-a-trip/references/checklist.md`
- **THEN** the reply is the one `read_page` gives for the file's vault path

#### Scenario: The skill's page lists its files
- **WHEN** an agent calls `read_page` with `skill://plan-a-trip`, and the skill's folder can be checked
- **THEN** the reply lists the skill's files, each text file with a ref that `read_page` opens

### Requirement: A skill address that opens nothing says what to do
Every address that finds no file, withheld ones included, SHALL get one not-found that says a skill added or changed a moment ago can be missing, to retry, and how to list a skill's files. A file that is not UTF-8 text SHALL be refused with what to do. While the skill list is being built, every address SHALL get one retryable answer. An unreadable list SHALL send the agent to search, with no retry promised. No address SHALL wait for page titles.

#### Scenario: An address names no file
- **WHEN** an agent reads `skill://plan-a-trip/references/missing.md`, or an address that leads out of the folder with `..`
- **THEN**, once the skill list is ready, the read fails as not found and names the address
- **AND** it says that a skill added or changed a moment ago can be missing for a short time, so to retry shortly, and that `read_page` with `skill://<name>` lists the skill's files with their refs

#### Scenario: A ready list does not show a skill yet
- **WHEN** the skill list is ready but has not taken in a skill added or changed a moment ago, and an agent reads an address of it
- **THEN** the refusal is the one an unknown address gets, which says to retry shortly

#### Scenario: A withheld skill
- **WHEN** a caller from whom the skill `plan-a-trip` is withheld reads an address of it
- **THEN** the refusal is the one an unknown skill gets

#### Scenario: A file that is no text
- **WHEN** an agent reads the address of a picture in a skill's folder
- **THEN** the read is refused as not UTF-8 text, naming the address and saying to open it with the app's resource tool or to ask the person

#### Scenario: The skill list is not ready yet
- **WHEN** the skill list is still being built and an agent reads any `skill://` address, of a skill that exists or not
- **THEN** every address gets the same retryable answer until the list is ready

#### Scenario: The skill list cannot be read
- **WHEN** the skill list cannot be read and an agent reads a `skill://` address
- **THEN** the refusal says to search for the skill's name and promises no retry

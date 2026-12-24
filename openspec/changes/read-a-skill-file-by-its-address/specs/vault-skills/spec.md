## ADDED Requirements

### Requirement: A skill's files open by their skill address
A page read SHALL take `skill://<name>/<path>` for a file of a live skill the caller sees, and `skill://<name>` for its page, and answer as for that vault path. While the skill list is being built, every address SHALL get one retryable answer, never waiting for page titles; a list that cannot be built SHALL NOT be promised to a retry. Any other address, withheld ones included, SHALL be one not-found. A write SHALL NOT take it. A served `SKILL.md` with files SHALL say a page read opens them.

#### Scenario: A helper with no resource tool reads a reference file
- **WHEN** the skill `plan-a-trip` holds `references/checklist.md` and an agent calls `read_page` with `skill://plan-a-trip/references/checklist.md`
- **THEN** the reply is the one `read_page` gives for the file's vault path

#### Scenario: An address names no file
- **WHEN** an agent reads `skill://plan-a-trip/references/missing.md`, or an address that leads out of the folder with `..`
- **THEN**, once the skill list is ready, the read fails as not found, naming the address, without waiting for page titles

#### Scenario: The skill list is not ready yet
- **WHEN** the skill list is still being built and an agent reads any `skill://` address, of a skill that exists or not
- **THEN** every address gets the same retryable answer until the list is ready, and none waits for page titles

#### Scenario: A withheld skill
- **WHEN** a caller from whom the skill `plan-a-trip` is withheld reads an address of it
- **THEN** the refusal is the one an unknown skill gets

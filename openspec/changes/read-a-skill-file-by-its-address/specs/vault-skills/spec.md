## ADDED Requirements

### Requirement: A skill's files open by their skill address
A page read SHALL take `skill://<name>/<path>` for a file in the folder of a live skill the caller sees, and `skill://<name>` for its page, and SHALL answer as it does for that vault path. Every other such address, a withheld skill or file included, SHALL read as the same not-found. A write SHALL NOT take the address. A served `SKILL.md` with folder files SHALL say that a page read opens them by it.

#### Scenario: A helper with no resource tool reads a reference file
- **WHEN** the skill `plan-a-trip` holds `references/checklist.md` and an agent calls `read_page` with `skill://plan-a-trip/references/checklist.md`
- **THEN** the reply is the one `read_page` gives for the file's vault path

#### Scenario: An address names no file
- **WHEN** an agent reads `skill://plan-a-trip/references/missing.md`, or an address that leads out of the folder with `..`
- **THEN** the read fails as not found, naming the address, and never as warming

#### Scenario: A withheld skill
- **WHEN** a caller from whom the skill `plan-a-trip` is withheld reads an address of it
- **THEN** the refusal is the one an unknown skill gets

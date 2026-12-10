## ADDED Requirements

### Requirement: A long skill page is an owner finding

Inspection SHALL report, to the vault owner only, one `long_core` finding with severity `warn` for each live skill whose `SKILL.md` body, without its frontmatter, has more lines than the authoring limit. The limit SHALL live in the skill limits data file with the documentation it came from and the day it was read. The finding SHALL NOT block a write, a turn or the catalogue.

#### Scenario: A long skill page is reported

- **WHEN** the authoring limit is 500 lines and a live skill's `SKILL.md` body has 620 lines
- **THEN** inspection reports one `long_core` finding for it, and the catalogue still lists the skill

#### Scenario: A short skill page is not reported

- **WHEN** the authoring limit is 500 lines and a live skill's `SKILL.md` body has 480 lines and a 30-line frontmatter
- **THEN** inspection reports no `long_core` finding for it

### Requirement: The scaffold ships a generic skill authoring guide

The shipped scaffold SHALL carry `references/skill-authoring.md`, linked from the part of `SKILL.md` that says how to save an owner skill. The guide SHALL name no person, product or vault-specific folder.

#### Scenario: The guide covers a skill's shape

- **WHEN** an agent reads `references/skill-authoring.md`
- **THEN** it learns: one job per skill with a description that says when to load it; a core body under the authoring limit with its section table near the top; sections one level deep in `references/`, linked from the core by their path relative to the skill's folder; rules every task needs in the core and examples in references; and edit in place, because Evermatter keeps the history and its findings advise but never block

#### Scenario: An agent saving a skill finds the guide

- **WHEN** an agent reads the shipped `SKILL.md` section on saving an owner skill
- **THEN** that section links `references/skill-authoring.md`

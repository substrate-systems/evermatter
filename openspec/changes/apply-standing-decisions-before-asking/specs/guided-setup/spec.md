## MODIFIED Requirements

### Requirement: Setup offers the learning instruction
`exomem setup` SHALL offer to place Exomem's instruction in the user-level instruction file of each client it wires: `CLAUDE.md` in the Claude Code configuration root and `AGENTS.md` in the Codex home. It SHALL show the text and ask before it writes, write it between named markers, and change nothing outside them. A non-interactive run SHALL write only when a flag asks. At `off` and `light` the text SHALL be the skills instruction alone; at other levels the skills, decision and learning instructions, in that order. Uninstall SHALL remove only the marked span.

#### Scenario: Interactive setup places the instruction after consent
- **WHEN** a user runs `exomem setup` interactively with Claude Code detected and the effective prominence is `balanced`
- **THEN** setup shows the learning instruction and asks whether to add it to the Claude Code `CLAUDE.md`
- **AND** on a yes, the file holds the text between the markers, and every line outside the markers is unchanged

#### Scenario: A re-run updates the marked span only
- **WHEN** setup runs again after the packaged text changed
- **THEN** setup replaces the text between the markers and reports the update
- **AND** text the user wrote outside the markers stays byte for byte

#### Scenario: A scripted setup does not edit the file unasked
- **WHEN** a user runs `exomem setup --yes` without the learning-instruction flag
- **THEN** setup does not create or change any client instruction file
- **AND** the summary names the flag that would add the instruction

#### Scenario: Quiet prominence is respected
- **WHEN** the effective prominence is `off` or `light`
- **THEN** setup offers the skills instruction without the decision instruction and without the learning instruction

#### Scenario: A level that recalls unprompted carries the decision instruction
- **WHEN** the effective prominence is `balanced` or `maximal`
- **THEN** the offered text holds the decision instruction between the skills instruction and the learning instruction
- **AND** the decision instruction asks the agent to recall at each decision point, to apply and cite with its date a decision that settles a routine choice unless the person is reconsidering it, and to ask about money, production, irreversible steps and anything made public

#### Scenario: Uninstall removes only the marked span
- **WHEN** the user removes Exomem's client integration
- **THEN** the marked span is gone and every other line of the file is unchanged

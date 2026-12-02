## MODIFIED Requirements

### Requirement: Experiment Outcome Is A Closed Categorical Enum
A page MAY carry `outcome:` when its note type declares the typed field `outcome`, as `experiment` and its promoted children do; its values are the verdict registry's keys. A frontmatter write that sets `outcome` to any other value SHALL be refused, and a frontmatter write that sets `outcome` on a page whose note type does not declare the field SHALL be refused. The field SHALL remain optional: a concluded experiment without a recorded outcome SHALL NOT be rejected by the write path.

#### Scenario: A valid outcome is accepted
- **WHEN** a caller patches an experiment page's frontmatter with `outcome` set to `refuted`
- **THEN** the write succeeds and the field is recorded

#### Scenario: An invalid outcome is refused
- **WHEN** a caller patches an experiment page's frontmatter with `outcome` set to `mostly-right`
- **THEN** the write is refused with an error naming the accepted values

#### Scenario: Every frontmatter-write boundary enforces the enum
- **WHEN** a caller creates a page with frontmatter carrying `outcome` set to a numeric value
- **THEN** the write is refused, exactly as the field-patch route refuses it

#### Scenario: Outcome belongs only to experiments
- **WHEN** a caller patches an insight page's frontmatter with `outcome` set to `confirmed`
- **THEN** the write is refused because the `insight` type does not declare the field

#### Scenario: A promoted child of experiment takes an outcome
- **WHEN** a vault promotes `field-trial` under `experiment`, and a caller patches a `field-trial` page's frontmatter with `outcome` set to `confirmed`
- **THEN** the write succeeds and the field is recorded

#### Scenario: Outcome shares the unit verdict vocabulary
- **WHEN** the accepted experiment outcome values and the accepted unit verdict values are compared
- **THEN** they are the same set

## ADDED Requirements

### Requirement: A decision trajectory follows authored reasons and evidence

`read_page(part="trajectory")` SHALL return admitted choices and deliberations with their original text, dates, precision, alternatives, evidence and links. It SHALL bound expansion, disclose truncation and distinguish display order from chronology. Evolution retains its existing page chains.

#### Scenario: A decision evolves on one page

- **WHEN** a decision records two alternatives and evidence, and a later constraint replaces an earlier one
- **THEN** the reader checks each target and shows both alternatives, the admitted evidence and the linked constraint change
- **AND** it keeps the stated reason separate from the alternatives

#### Scenario: Options do not establish a decision

- **WHEN** an author links alternatives to an open question without naming a choice
- **THEN** the trajectory shows the open options and the standing rules omit the deliberation
- **AND** a later decision that answers the question supplies the outcome

#### Scenario: A date supplies no rationale

- **WHEN** the decision states the choice and its only context is a date
- **THEN** the trajectory keeps the date as context and infers no reason from context or links

#### Scenario: Truncation does not disclose withheld evidence

- **WHEN** an authorized decision has withheld evidence and more visible alternatives than fit
- **THEN** the response states that the alternatives are incomplete without exposing a withheld item or count

## MODIFIED Requirements

### Requirement: Observe Memory Reconstruction Preserves Unowned Metadata
`observe_memory` SHALL re-emit the rows it owns (category, id, tags, context, relations, verdict, and check_by) from the resolved arguments, and SHALL preserve every other authored leading row of a rich unit verbatim, except that `until_precision` follows a changed `until`. On update, an omitted governed argument SHALL keep the current value and an empty string SHALL clear it. The round-trip assertion SHALL cover the preserved rows, so a dropped row fails the write instead of committing silently.

#### Scenario: An unrelated content edit keeps the verdict
- **WHEN** a caller updates only the content of a rich unit that carries `- verdict: refuted`
- **THEN** the rewritten unit still carries that verdict row and the returned unit still reports it

#### Scenario: An unknown authored metadata row survives an update
- **WHEN** a caller updates only the content of a rich unit that carries an authored metadata row the parser does not interpret
- **THEN** the rewritten unit still carries that row verbatim

#### Scenario: An explicit empty value clears a governed key
- **WHEN** a caller updates a rich unit carrying `- verdict: refuted` and passes `verdict` as an empty string
- **THEN** the rewritten unit carries no verdict row

#### Scenario: A supplied value replaces the current one
- **WHEN** a caller updates a rich unit carrying `- verdict: inconclusive` and passes `verdict` as `confirmed`
- **THEN** the rewritten unit carries `- verdict: confirmed`

#### Scenario: The client sends back the date that it read
- **WHEN** a client edits the text of a claim that ended in a known year and sends the stored date unchanged
- **THEN** the claim keeps its `until_precision: year` row

#### Scenario: A corrected end date drops the old precision
- **WHEN** a client updates a claim with `until_precision: year` and passes a different full date as `until`
- **THEN** the rewritten claim carries the new date and no `until_precision` row

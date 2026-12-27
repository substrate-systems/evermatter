## MODIFIED Requirements

### Requirement: Observe Memory Reconstruction Preserves Unowned Metadata
`observe_memory` SHALL reconstruct a rich unit without discarding any authored leading metadata row it does not itself own. Rows for keys the command owns — category, id, tags, context, relations, verdict, and check_by — SHALL be re-emitted from the resolved arguments; every other authored row SHALL be preserved verbatim. The governed metadata arguments SHALL be preserve-by-default on update, where omitting an argument keeps the current value and passing an empty string clears it. The `until_precision` row describes the end date: it SHALL be preserved while `until` is omitted or repeats the stored date, and SHALL be replaced or dropped with an `until` that states another date, a precision of its own, or an empty string. The command's round-trip assertion SHALL cover the preserved rows, so a dropped row fails the write instead of committing silently.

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

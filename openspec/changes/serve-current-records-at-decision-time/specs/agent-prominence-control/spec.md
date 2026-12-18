## ADDED Requirements

### Requirement: A Records row shown out of date is a corrected claim

The always-loaded capture rules SHALL state, in a sentence of their own after the correction sentence, that the agent fixes a Records row when the person, or a note that it already read, shows the row is out of date. The agent SHALL revise it with `edit_record` under `proactive_capture`, citing the source in `why`. The sentence SHALL tell the agent not to search for such a note. No word list or detector SHALL decide that a row is out of date.

#### Scenario: A newer note corrects a tracked row

- **WHEN** the effective `proactive_capture` is `silent` and the agent reads a newer saved note that shows a Records row is out of date
- **THEN** the served capture policy tells the agent to revise the row with `edit_record` and to cite that note in `why`

#### Scenario: The hook renders the sentence within its cap

- **WHEN** the retrieve hook renders the activation `capture_policy` block for any `proactive_capture` and `link_acceptance` setting other than `off`
- **THEN** the rendered block carries the sentence and stays within the hook's capture-policy bound

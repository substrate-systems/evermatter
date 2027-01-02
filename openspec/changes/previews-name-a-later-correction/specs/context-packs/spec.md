## ADDED Requirements

### Requirement: A lede names a later correction

Where a unit of a page replaces another, the `lede` of the page's `claims` and its `lede` as a neighbour SHALL carry the notice or the count that the context-activation requirements "The notice of a correction" and "Words that state no replaced text" describe, within the limit of that lede.

A neighbour's lede is then its one sentence and that notice or count. A claim that starts behind the sentence, or behind the cut of a lede, is counted and not quoted.

#### Scenario: A pack does not serve the old claim alone
- **WHEN** the first paragraph of a packed page states a claim that a later observation of the page replaces
- **THEN** the lede of its claims also states the text that holds now

#### Scenario: A neighbour's sentence holds and a later one was corrected
- **WHEN** the first sentence of a neighbour still holds, and a later sentence of its first paragraph was corrected
- **THEN** its lede is that first sentence and "(1 corrected line on this page)", and does not quote the correction

### Requirement: A lede that is served whole or not at all

Where a lede is served whole or not at all, a lede that states a replaced text SHALL be withheld when its notice does not fit whole. Any other lede SHALL stand without a count that does not fit.

#### Scenario: The count does not fit
- **WHEN** such a lede states no corrected claim, its page corrected one, and the lede fits only without the count
- **THEN** the lede is served whole, without the count

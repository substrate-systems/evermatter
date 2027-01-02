## ADDED Requirements

### Requirement: A lede names a later correction

Where a page holds a unit that another unit of the same page replaces, the `lede` of its `claims` and its `lede` as a neighbour SHALL carry, beside their own words, the notice or the count that the context-activation requirements "The notice of a correction" and "Words that state no replaced text" describe, within the limit of that lede. A neighbour's lede is then its one sentence and that notice or count, judged on the paragraph that the sentence opens.

#### Scenario: A pack does not serve the old claim alone
- **WHEN** the first paragraph of a packed page states a claim that a later observation of the page replaces
- **THEN** the lede of its claims also states the text that holds now

### Requirement: A lede that is served whole or not at all

Where a lede is served whole or not at all, a lede that states a replaced text SHALL be withheld when its notice does not fit whole. Any other lede SHALL stand without a count that does not fit.

#### Scenario: The count does not fit
- **WHEN** such a lede states no corrected claim, its page corrected one, and the lede fits only without the count
- **THEN** the lede is served whole, without the count

## ADDED Requirements

### Requirement: The finding of an unlinked page names what links it

A `RELATION_DISPOSITION_MISSING` or `RELATION_DISPOSITION_STALE` finding SHALL carry the registry list of specific relations as its options, and a serialised finding list SHALL leave it out. Its text SHALL be true for a page without a link, for a link to an absent page and for an unknown kind. Its advice SHALL name an edit of the saved page that adds a prose link or one of the first three relations. It SHALL NOT tell the agent to send the page again or that a review is required.

#### Scenario: A page that links to no other page is told what links it
- **WHEN** `create_note` saves a page that links to no other page
- **THEN** the finding names an edit that adds a prose link or a specific relation, and no second create
- **AND** an edit that adds a line with the first named relation to another note commits and clears the finding

#### Scenario: Following the advice leaves one page
- **WHEN** an agent does what the finding says after a create that saved
- **THEN** the vault holds one page with the fact, and that page holds the link

## REMOVED Requirements

### Requirement: A disposition refusal names what links the page

**Reason**: The page saves, so there is no refusal to name it in.

**Migration**: "The finding of an unlinked page names what links it" keeps the options. The advice names an edit in place of a retry.

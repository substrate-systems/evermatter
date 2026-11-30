## ADDED Requirements

### Requirement: Evermatter Reports The Owner's Person Page
Bootstrap and `recall_context` SHALL report `owner_page` to the owner audience: the title and stable reference of the one live person page that is the owner's, or else the state `unidentified`, `ambiguous` or `unknown`, never an empty value. A guest audience SHALL receive no `owner_page`.

#### Scenario: One owner page
- **WHEN** exactly one live person page is the owner's
- **THEN** bootstrap reports `owner_page` with that page's title and reference

#### Scenario: No owner page
- **WHEN** no live person page is the owner's
- **THEN** bootstrap reports `owner_page` as `unidentified` with the route that sets it

#### Scenario: Two pages claim the identity
- **WHEN** two live person pages claim to be the owner's
- **THEN** bootstrap reports `owner_page` as `ambiguous` and names both pages
- **AND** an upkeep finding names both pages

#### Scenario: The identity has not loaded
- **WHEN** the identity has not loaded on the serving thread
- **THEN** bootstrap reports `owner_page` as `unknown` and asks the agent for nothing

#### Scenario: A guest caller
- **WHEN** a guest audience calls bootstrap
- **THEN** the response carries no `owner_page`

### Requirement: Missing And Ambiguous Identity Is Actionable
An `unidentified` report SHALL name the route that sets the owner's page. An `ambiguous` report SHALL name every page that claims the identity, and Evermatter SHALL NOT choose one of them.

#### Scenario: The ambiguous state names its pages
- **WHEN** two live person pages claim the identity
- **THEN** the report names both pages and Evermatter uses neither as the owner's page

### Requirement: The Owner's Page Changes Only On The Owner's Confirmation
A writer SHALL set or move the owner's page only after the owner confirms that exact page. A migration of existing relationship values SHALL write only the lines that the owner confirms, and SHALL leave every unconfirmed page unchanged.

#### Scenario: Unconfirmed migration line
- **WHEN** a migration proposal lists a relation for a person page and the owner does not confirm it
- **THEN** that page stays unchanged

## ADDED Requirements

### Requirement: The sentence after a saved observation quotes it

The base `user_summary` of a committed or replayed observation that was added or updated SHALL read `<verb> in <path>: "<text>"`. The text SHALL come from the unit in the stored leaf result, with links read by their label and line breaks as spaces. More than 160 characters SHALL end at a word with "…". Where the reply withholds the page, or the terminal holds no unit, the sentence SHALL carry no text. Every other write SHALL keep its sentence.

#### Scenario: A fact is added to a page

- **WHEN** a caller adds the observation "The [[Kiln]] notes are written the same evening." to the page "Pottery" through MCP
- **THEN** `user_summary` reads `Saved in Pottery: "The Kiln notes are written the same evening." (<store name>)`

#### Scenario: The same save is sent again

- **WHEN** the stored terminal of that save is replayed
- **THEN** the sentence quotes the same text and starts with "Already saved"

#### Scenario: The page was closed since

- **WHEN** a replay reaches a caller from whom the page is withheld
- **THEN** no part of the reply holds the text

#### Scenario: A save waits

- **WHEN** a save is accepted and not yet applied, or its outcome is not known
- **THEN** the reply does not say that the text was saved

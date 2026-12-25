## ADDED Requirements

### Requirement: The sentence after a saved observation quotes it

The base `user_summary` of an observation whose words the call stored SHALL read `<verb> in <path>: "<text>"`. The text SHALL come from the unit in the stored leaf result, with each link read by its label or its page's name, in one line. A text of more than 160 characters SHALL end with "…". Every other write SHALL keep its sentence. An assessment, a preview, a waiting save and a save with an unknown outcome SHALL quote nothing.

#### Scenario: A fact is added to a page

- **WHEN** a caller adds the observation "The [[Kiln]] notes are written the same evening." to the page "Pottery" through MCP
- **THEN** `user_summary` reads `Saved in Pottery: "The Kiln notes are written the same evening." (<store name>)`

#### Scenario: A fact replaces another

- **WHEN** a caller corrects or supersedes that observation
- **THEN** the sentence quotes the new words

#### Scenario: The same save is sent again

- **WHEN** the same request returns its stored terminal
- **THEN** the sentence quotes the same text

#### Scenario: A fact is only judged

- **WHEN** a caller records a verdict on an observation
- **THEN** the sentence does not quote it as saved

#### Scenario: A preview

- **WHEN** a caller previews an observation
- **THEN** the reply holds no sentence that says it was saved

## MODIFIED Requirements

### Requirement: A short reply keeps the turn's own skills while they fit after the leads

Without room for the catalogue, a compact connector reply SHALL keep in `turn_items`, while they fit, the turn's items: those the engine named, then, within `skills_turn_max_chars`, those whose page it reached or that share its words. From the default size up, it SHALL name others within 600 characters or a smaller `skills_names_max_chars`. `note` SHALL count the rest and how to find them. `turn_items` SHALL yield before anything the turn reached and before `user_summary` or `limits` shorten.

#### Scenario: Names cost no find

- **WHEN** a reply has no room for the catalogue
- **THEN** it holds as many finds, rows and rules, and as much of each save notice, as it would without the names

#### Scenario: A listed skill fits the turn

- **WHEN** the owner asks about a price in lower case, one of many listed skills is about prices, and the reply has no room for the list
- **THEN** `turn_items` holds that skill with its `ref`, and `note` counts the others that the reply does not name

#### Scenario: A fitting skill and a lead do not both fit

- **WHEN** a reply has room for the leads or for an own item, but not for both
- **THEN** it holds the leads, and its summary and limits are those of the same packet without own items

#### Scenario: A fitting skill is known by name only

- **WHEN** the catalogue could give a fitting skill by name alone
- **THEN** `turn_items` holds its kind and name, and `names_advice` says how to open it

#### Scenario: No skill fits the turn

- **WHEN** no listed or named item fits the turn
- **THEN** below the default size the block holds the count and the two calls, and from the default size up the names that fit their bound, the count and the search call

#### Scenario: Skills without a description
- **WHEN** a reply of the default size has no room for the skills' lines
- **THEN** it names them, and one of the names opens the skill in `read_page`

#### Scenario: A skill in a closed folder

- **WHEN** a skill lies in a folder that the owner set to `excluded`, and any caller, the owner too, sends a default recall
- **THEN** the reply neither names nor counts it

#### Scenario: The vault turned the names of skills off
- **WHEN** the vault sets `skills_names_max_chars` to 0 and a compact connector recall of the default size has no room for the list
- **THEN** the reply names no skill outside `turn_items`, and the note counts them

## ADDED Requirements

### Requirement: The note about a late skills list follows what the caller may see

The note that the list of skills may be behind SHALL count only skill pages that the caller may see outside the `excluded` folders. When the release rules cannot decide a page for a restricted caller, a deleted page included, that page SHALL NOT count.

#### Scenario: A withheld skill was just written
- **WHEN** a skill page that a restricted caller may not see waits to enter the list
- **THEN** the caller's reply equals the reply without that page, and the owner's reply has the note

#### Scenario: A skill in a closed folder was just written
- **WHEN** a skill page in an `excluded` folder waits to enter the list
- **THEN** no reply has the note for it, the owner's included

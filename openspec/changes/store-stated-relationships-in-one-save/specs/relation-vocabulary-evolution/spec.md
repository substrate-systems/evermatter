## ADDED Requirements

### Requirement: The listed observation tool stores a stated relationship in one save

The listed `add_observation` description SHALL tell a client that has only the tool list to store a stated, definite relationship between two resolved Entities in the same call as the statement. It SHALL name the operation that returns the registered relation and direction, and SHALL list no relation keys. It SHALL keep denied and uncertain relationships in the text only. The example call SHALL commit when its pages exist.

#### Scenario: A stated relationship is stored with its statement
- **WHEN** a client that has only the listed tools is asked to save that one existing organisation supplies another with a named product
- **THEN** the description leads it to one `add_observation` call whose text keeps the product and whose `links` carry the registered relation in the stated direction

#### Scenario: A denied or possible relationship stays in the text
- **WHEN** the person says that someone never worked at a company, or that a firm might become a supplier
- **THEN** the description tells the client to save the statement and to send no relation for it

#### Scenario: The example is a valid call
- **WHEN** a client sends the example of `add_observation` for pages that exist
- **THEN** the write commits with the relation that the example carries

### Requirement: The listed observation tool dates an ended relationship

The listed `add_observation` description SHALL tell the client to send `until` with a relationship that has ended: the stated date, month or year or, when none is stated, the day on which the person said that it was over.

#### Scenario: An ended relationship becomes history
- **WHEN** the person says that someone used to work at an existing company and gives no date
- **THEN** the description leads the client to store the relation with `until` set to the day of the statement, and recall marks it as history after that day

#### Scenario: Only the year of the end is stated
- **WHEN** a person says that one resolved Entity supplied another until 2015
- **THEN** the description leads the client to send `until` as `2015`, and recall marks the relation as history

### Requirement: An end date accepts a month or a year alone

An `until` sent with an added or edited observation SHALL accept a calendar month (`YYYY-MM`) or year (`YYYY`) alone. The claim SHALL keep the last day of that period and the `until_precision` that names it. An edit that omits `until`, or sends the date that the claim holds, SHALL keep the stored precision; an edit with another date or an empty `until` SHALL drop it.

#### Scenario: The relationship ended in the current year
- **WHEN** a client saves in March 2027 that a person left an organization, with `until` set to `2027`
- **THEN** the claim holds `until: 2027-12-31` with `until_precision: year`, and readers mark the relation as history on the same day

#### Scenario: The client sends back the date that it read
- **WHEN** a client edits the text of a claim that ended in a known year and sends the stored date unchanged
- **THEN** the claim keeps its year precision

### Requirement: The listed observation text keeps the observer

The listed `add_observation.text` description SHALL tell the client to keep who saw, read, heard or did what the text reports, when the person states it, so that one person's observation is not stored as a plain fact.

#### Scenario: The observer survives the save
- **WHEN** the person says that they read or saw something themselves
- **THEN** the `text` description tells the client to say who read or saw it instead of stating the content as a fact

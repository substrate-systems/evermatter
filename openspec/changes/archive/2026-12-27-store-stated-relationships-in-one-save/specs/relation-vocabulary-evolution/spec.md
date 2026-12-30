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

The listed `add_observation` description SHALL tell the client to send `until` with a relationship that has ended: the stated date, month or year or, when none is stated, `<=` and the day on which the person said that it was over. It SHALL tell the client to save each relationship in its own call, and to send an end that is still to come as its last day.

#### Scenario: An ended relationship becomes history
- **WHEN** the person says that someone used to work at an existing company and gives no date
- **THEN** the description leads the client to send `until` as `<=` and the day of the statement, and recall marks the relation as history on that day, with the date as an upper bound

#### Scenario: Only the year of the end is stated
- **WHEN** a person says that one resolved Entity supplied another until 2015
- **THEN** the description leads the client to send `until` as `2015`, and recall marks the relation as history

#### Scenario: One statement holds an old and a current relationship
- **WHEN** a person says that someone worked at one company until 2015 and now works at another
- **THEN** the description leads the client to two calls, and only the first carries `until`

### Requirement: A saved relationship is ended where it stands

The listed `edit_note` tool SHALL take `until` with the action `edit_observation`, in every form that `add_observation` takes, and pass it to the same write. The listed `add_observation` description SHALL tell the client to end a claim that already says the relationship still holds with that action, instead of adding a second claim. An `edit_note` call that sends or clears an end SHALL keep the tags, context and links that it omits, and an empty value SHALL clear them.

#### Scenario: Someone leaves an employer that is on record
- **WHEN** a page holds a current claim that a person works at a company, and the user says that the person left in 2024
- **THEN** the description leads the client to edit that claim with `until` set to `2024`
- **AND** the page then holds one claim with its link, tags and context, which readers mark as history, and no current claim of the same relationship

#### Scenario: A saved claim holds an ended and a current relationship
- **WHEN** one claim links a person to two companies, and the user says that the person left only the first
- **THEN** the descriptions lead the client to end that claim with only the first link, and to save the second relationship in its own call

#### Scenario: An older client replaces a claim
- **WHEN** a client sends `observe_memory` an update with new text and `until`, and without `keep_omitted`
- **THEN** the omitted tags, context and relations are replaced by nothing, as before

### Requirement: A past end may be known to less than the day

An `until` on an added or edited observation SHALL accept, besides a full date, a year (`YYYY`), a month (`YYYY-MM`) or an upper bound (`<=YYYY-MM-DD`). The claim SHALL keep the last day of the period, or the bound, with its `until_precision`. The write SHALL refuse a period that has not begun or a bound later than tomorrow, and ask for the last day as a full date. It SHALL refuse a claim that its end already makes history while its `as_of` is later than tomorrow.

#### Scenario: The relationship ended in the current year
- **WHEN** a client saves in March 2027 that a person left an organization, with `until` set to `2027`
- **THEN** the claim holds `until: 2027-12-31` with `until_precision: year`, and readers mark the relation as history on the same day

#### Scenario: The end is still to come
- **WHEN** a client saves in March 2027 that a contract runs until the end of 2028, with `until` set to `2028`
- **THEN** the write is refused, nothing is stored, and the refusal asks for the last day
- **AND** the same save with `until` set to `2028-12-31` commits and reads as current

#### Scenario: The claim would end before it starts
- **WHEN** a client saves on 27 December 2026 a claim with `as_of` set to `2026-12-30` and `until` set to `2026-12`
- **THEN** the write and its preview are refused, because the period has begun and would make a claim history that has not started

### Requirement: An edited end date carries its own precision

The `until_precision` row SHALL stay while an edit omits `until` or repeats the stored date. An edit with another date, a form that names its own precision, or an empty `until` SHALL replace or drop the row, because it described the old end.

#### Scenario: A full date corrects a known year
- **WHEN** a client updates a claim that ended in a known year and sends a different full date
- **THEN** the claim holds that date and no `until_precision` row

#### Scenario: A repeated date keeps an upper bound
- **WHEN** a client updates the text of a claim with `until_precision: on_or_before` and repeats its date
- **THEN** the claim keeps the row

### Requirement: The listed observation text keeps the observer

The listed `add_observation.text` description SHALL tell the client to keep who saw, read, heard or did what the text reports, when the person states it, so that one person's observation is not stored as a plain fact.

#### Scenario: The observer survives the save
- **WHEN** the person says that they read or saw something themselves
- **THEN** the `text` description tells the client to say who read or saw it instead of stating the content as a fact

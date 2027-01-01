# entity-life-dates Specification

## Purpose

Entity pages hold a birth date and a death date with how well each is known, and every reader gets the age worked out for its own day, so a stated age stays right in later years. Agents that save a person or an animal are told where these dates go.

## Requirements

### Requirement: A Life Date Is One Value That States Its Precision
`birth_date` and `death_date` SHALL each hold one value: a day, a month or a year in ISO form, with `~` after it for an estimate. `death_date` SHALL also accept `../` before a day, for a death on or before it. A value that YAML reads as a number or a date SHALL read as that year or day. One call SHALL save the date and its precision.

#### Scenario: An estimated year in one call
- **WHEN** a caller sets `birth_date` to `2011~` on a person page
- **THEN** one write saves it, and a read shows the birth date as about 2011

#### Scenario: A year typed by hand
- **WHEN** a page holds `birth_date: 2011` as a number
- **THEN** a read shows the birth date as 2011

### Requirement: Every Writer Checks A Life Date The Same Way
A write that changes a life date or the page's type SHALL be refused, before any change, when the value has no accepted form, when the earliest day of a birth or a death is after the owner's local day, when the latest day of the death is before the earliest birth, or when the type has no life span. The message SHALL name the field and what it accepts. A stored value SHALL NOT block a write that changes neither.

#### Scenario: A form that is not accepted
- **WHEN** a caller sets `birth_date` to `about 2011`
- **THEN** the write is refused, and the message lists the forms with `2011~` for an estimate

#### Scenario: An impossible day
- **WHEN** a caller sets `birth_date` to `2011-02-30`
- **THEN** the write is refused with the same message, which names the field and the forms

#### Scenario: A birth and a death in the same year
- **WHEN** a page has `birth_date: 2015` and a caller sets `death_date` to `2015-03-01`
- **THEN** the write succeeds

#### Scenario: A kind move to a type without a life span
- **WHEN** a person page with a birth date is moved to `organization`
- **THEN** the move is refused, and the message names the field

#### Scenario: An old value does not block other work
- **WHEN** a page holds `birth_date: spring 2011` and a caller adds an observation
- **THEN** the observation is saved

### Requirement: Facets Take The Life Dates
The `facets` argument SHALL take the life dates on every type with a life span, declared or not, and SHALL check them as any other write of a life date.

#### Scenario: A new person with an estimated birth
- **WHEN** a caller creates a person with `facets: {birth_date: "2011~"}` and the type declares no such facet
- **THEN** the page is created with that birth date

### Requirement: A Declared Life Date Facet Stays Valid
A vault facet named as a life date SHALL stay valid. Its values SHALL read as the shipped field, and its type SHALL take life dates whatever its `life_span`. A facet of several values SHALL keep its own rules at creation, move and edit, and its page SHALL show no age. The audit SHALL report a facet of one value as no longer needed when its type has a life span, and SHALL NOT report it as a registry finding.

#### Scenario: A vault that declared the facet first
- **WHEN** a vault's animal type declares a `birth_date` facet and a caller writes it through `facets`
- **THEN** the write succeeds, and a read of the page gives the age

#### Scenario: A facet of several values
- **WHEN** a vault's person type declares `birth_date` as a facet of several values and a caller creates a person with a list of dates
- **THEN** the write succeeds under the facet's own rules, and a read gives no age
- **AND** an edit to a value that the facet does not take is refused, and the page keeps its dates

### Requirement: Page Readers Work Out The Age On The Day Of The Read
`read_page`, its frontmatter-only form and `fetch` SHALL give the life dates and the age of an entity page whose birth date the caller may see. On any other page the keys SHALL stay ordinary keys. The age SHALL be the full years up to the owner's local day. No page, index, cache or version hash SHALL hold it. A stored value that breaks a rule SHALL give no age, and the reply SHALL say why. A page that holds a life date which the vault's registry no longer reads SHALL give no age.

#### Scenario: The day before and the day of a birthday
- **WHEN** a page has `birth_date: 1990-06-15` and it is read on 14 and on 15 June 2026
- **THEN** the first read says 35 and the second says 36

#### Scenario: A note that another app wrote
- **WHEN** an ordinary note holds `birth_date: 12/05/1990`
- **THEN** a read shows the key as it is, with no age, and an edit of the note is not refused for it

#### Scenario: A retired death date
- **WHEN** a page has a birth and a death date, and the vault retires `death_date` in its registry
- **THEN** a read gives no age

#### Scenario: A caller who may not see the date
- **WHEN** a restricted caller reads a page whose birth date is withheld from them
- **THEN** the reply holds neither the date nor the age

### Requirement: An Age Says No More Than Its Date
The earliest and the latest possible birth SHALL each be counted, and the latest SHALL NOT be after the day counted to. The age SHALL be one value when they agree, "X or Y" when they are one apart, and "from X to Y" otherwise. An estimated date SHALL count as the middle of its period, a year as 1 July, and SHALL mark the age "about". An age SHALL never be below zero, and zero SHALL read as "under 1".

#### Scenario: Only the year is known
- **WHEN** a page has `birth_date: 1990` and it is read on 1 March 2026
- **THEN** the age is given as 35 or 36

#### Scenario: An estimate
- **WHEN** a page has `birth_date: 2011~` and it is read on 1 October 2026
- **THEN** the age is given as about 15

#### Scenario: Born this year
- **WHEN** a page has `birth_date: 2026` and it is read on 1 March 2026
- **THEN** the age is given as under 1

### Requirement: An Age Stops At Death
When a page has a death date, the age SHALL be the age at death, from the earliest and the latest possible day of each date, and the latest death SHALL NOT be after the day of the read. When the death is known only by an upper bound, there SHALL be no age.

#### Scenario: A known death date
- **WHEN** a page has `birth_date: 1930-02-01` and `death_date: 2010-05-01`
- **THEN** a read in any later year gives the age at death as 80

#### Scenario: A death in the current year
- **WHEN** a page has `birth_date: 1950-06-01` and `death_date: 2026`, and it is read on 1 March 2026
- **THEN** the age at death is given as 75

#### Scenario: A death known only by an upper bound
- **WHEN** a page has a birth date and `death_date: ../2026-12-26`
- **THEN** a read shows that the death came by that day and gives no age

### Requirement: Agents Learn The Fields Without The Skill
The first bootstrap SHALL name the section that says how to save a birthday or an age. That section SHALL give the fields and their accepted forms once. The guidance SHALL say that an age, a birthday or a death that the person states is saved as a life date, and how a stated age becomes an estimate.

#### Scenario: A stated age
- **WHEN** a person says on 3 May 2024 that their horse is 12, and the agent saves it
- **THEN** the horse's page holds `birth_date: 2011~`, and a read that day gives about 12

### Requirement: A Refused Page Type Leads To The Entity And Its Dates
When a typed note names an active entity type or the entity page type, the refusal SHALL name the operation that creates the entity, its arguments and the entity type. For a type with a life span it SHALL also say that life dates go in `facets`, which field takes a birthday, an age or a death, and the date form. A name that is a line category SHALL keep its own answer.

#### Scenario: A note of type person
- **WHEN** an agent creates a note with the type `person`
- **THEN** nothing is saved, and the refusal names `connections.create_entity`, `entity_type: 'person'`, and `birth_date` and `death_date` in `facets`

#### Scenario: A type without a life span
- **WHEN** an agent creates a note with the type `library`
- **THEN** the refusal names the entity operation and no life date

### Requirement: Date Guidance Follows The Caller's Access To The Registry
The bootstrap and the refusal of an entity type SHALL name the life-date fields of the page-field registry only for a caller who may read that registry. Any other caller SHALL get the shipped fields, whatever the vault changed.

#### Scenario: A withheld registry retires a field
- **WHEN** the vault retires `death_date` in a registry that the caller may not read
- **THEN** the bootstrap and the refusal give that caller the same text as before

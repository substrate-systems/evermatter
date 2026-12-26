## ADDED Requirements

### Requirement: A Life Date Is One Value That States Its Precision
`birth_date` and `death_date` SHALL each hold one value: a day, a month or a year in ISO form, with `~` after it for an estimate. `death_date` SHALL also accept `../` before a day, for a death on or before it. A year stored as a number SHALL read as that year. One call SHALL save the date and its precision.

#### Scenario: An estimated year in one call
- **WHEN** a caller sets `birth_date` to `2011~` on a person page
- **THEN** one write saves it, and a read shows the birth date as about 2011

#### Scenario: A year typed by hand
- **WHEN** a page holds `birth_date: 2011` as a number
- **THEN** a read shows the birth date as 2011

### Requirement: Every Writer Checks A Life Date The Same Way
A write that changes a life date or the page's type SHALL be refused, before any change, when the value has no accepted form, when the birth is after the day of the write, when the death is before the birth, or when the type has no life span. The message SHALL name the field and what it accepts. A stored value SHALL NOT block a write that changes neither.

#### Scenario: A form that is not accepted
- **WHEN** a caller sets `birth_date` to `about 2011`
- **THEN** the write is refused, and the message lists the forms with `2011~` for an estimate

#### Scenario: A kind move to a type without a life span
- **WHEN** a person page with a birth date is moved to `organization`
- **THEN** the move is refused, and the message names the field

#### Scenario: An old value does not block other work
- **WHEN** a page holds `birth_date: spring 2011` and a caller adds an observation
- **THEN** the observation is saved

### Requirement: A Facet Of The Same Name Keeps Working
A vault facet named as a life date SHALL stay valid, and its values SHALL read as the shipped field. The audit SHALL report the facet as no longer needed, and SHALL NOT report it as a registry finding.

#### Scenario: A vault that declared the facet first
- **WHEN** a vault's animal type declares a `birth_date` facet and a caller writes it through `facets`
- **THEN** the write succeeds, and a read of the page gives the age

### Requirement: Page Readers Work Out The Age On The Day Of The Read
`read_page`, its frontmatter-only form and `fetch` SHALL give the life dates and the age of a page whose birth date the caller may see. The age SHALL be the full years up to the owner's local day. No page, index, cache or version hash SHALL hold it. A stored value that breaks a rule SHALL give no age, and the reply SHALL say why.

#### Scenario: The day before and the day of a birthday
- **WHEN** a page has `birth_date: 1990-06-15` and it is read on 14 and on 15 June 2026
- **THEN** the first read says 35 and the second says 36

#### Scenario: A caller who may not see the date
- **WHEN** a restricted caller reads a page whose birth date is withheld from them
- **THEN** the reply holds neither the date nor the age

### Requirement: An Age Says No More Than Its Date
The earliest and the latest possible birth SHALL each be counted, and the latest SHALL NOT be after the day counted to. The age SHALL be one value when they agree, "X or Y" when they are one apart, and "from X to Y" otherwise. An estimate SHALL give one value marked "about", counted from the middle of its period. An age SHALL never be below zero, and zero SHALL read as "under 1".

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
When a page has a death date, the age SHALL be the age at death, from the earliest and the latest possible day of each date. When the death is known only by an upper bound, there SHALL be no age.

#### Scenario: A known death date
- **WHEN** a page has `birth_date: 1930-02-01` and `death_date: 2010-05-01`
- **THEN** a read in any later year gives the age at death as 80

#### Scenario: A death known only by an upper bound
- **WHEN** a page has a birth date and `death_date: ../2026-12-26`
- **THEN** a read shows that the death came by that day and gives no age

### Requirement: Agents Learn The Fields Without The Skill
The bootstrap SHALL name the life dates and their accepted forms once. The guidance SHALL say that an age, a birthday or a death that the person states is saved as a life date, and how a stated age becomes an estimate.

#### Scenario: A stated age
- **WHEN** a person says on 3 May 2024 that their horse is 12, and the agent saves it
- **THEN** the horse's page holds `birth_date: 2011~`, and a read that day gives about 12

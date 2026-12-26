## ADDED Requirements

### Requirement: An Entity Page Holds Its Life Dates As Fields
A page whose type has a life span MAY carry `birth_date` and `death_date`, each an ISO calendar date, with `birth_date_precision` and `death_date_precision` beside them. The shipped page-field pack SHALL declare both fields, and code SHALL find them by their role. A date that names no precision SHALL be exact to the day.

#### Scenario: An exact birth date
- **WHEN** a person page has `birth_date: 1990-06-15` and no precision
- **THEN** a read shows the birth date as 15 June 1990

#### Scenario: A vault facet with the same name
- **WHEN** a vault declared a facet named `birth_date` before this change and a page holds an ISO date in it
- **THEN** the page's value is read as the shipped field, and one finding names the facet to remove

### Requirement: A Life Date States How Much Of It Is Known
A birth date SHALL accept the precisions `day`, `month`, `year` and `about_year`; a death date SHALL accept those and `on_or_before`. The date-precision pack SHALL declare which field takes which precision. A month or year date SHALL hold the first day of its period. An unknown precision, or a date that is not the first day of its period, SHALL be refused with the value to send instead.

#### Scenario: An estimated year
- **WHEN** a page has `birth_date: 2011-01-01` and `birth_date_precision: about_year`
- **THEN** a read shows the birth date as about 2011

#### Scenario: A precision that a birth date does not take
- **WHEN** a caller sends `birth_date_precision: on_or_before`
- **THEN** the write is refused, and the message lists the precisions that a birth date takes

### Requirement: Readers Work Out The Age On The Day Of The Read
Each reader that serves an entity page's fields SHALL add the age when the page has a birth date that the caller may see. The age SHALL be the full years on the day of the read. No page, index or stored projection SHALL hold the age.

#### Scenario: The day before and the day of a birthday
- **WHEN** a page has `birth_date: 1990-06-15` and it is read on 14 and on 15 June 2026
- **THEN** the first read says 35 and the second says 36

#### Scenario: A caller who may not see the date
- **WHEN** a restricted caller reads a page whose birth date is withheld from them
- **THEN** the reply holds neither the date nor the age

#### Scenario: A birth date in the future
- **WHEN** a page's birth date is after the day of the read
- **THEN** the reply holds the date and no age, and the audit reports the page

### Requirement: An Age Says No More Than Its Date
The age SHALL be one value when the earliest and the latest possible birth give the same number, and both values otherwise. For `about_year` it SHALL be one value marked as an estimate, counted from 1 July of that year. Under two years, a date known to the month or the day SHALL give the age in months.

#### Scenario: Only the year is known
- **WHEN** a page has a birth date of 1990 with precision `year` and it is read on 1 March 2026
- **THEN** the age is given as 35 or 36

#### Scenario: An estimate
- **WHEN** a page has a birth date of about 2011 and it is read on 1 October 2026
- **THEN** the age is given as about 15

#### Scenario: A young animal
- **WHEN** a page has `birth_date: 2026-04-10` and it is read on 1 October 2026
- **THEN** the age is given as 5 months

### Requirement: An Age Stops At Death
When a page has a death date, readers SHALL give the age at death and SHALL NOT count to the day of the read. When the death date is only an upper bound, readers SHALL give no age.

#### Scenario: A known death date
- **WHEN** a page has `birth_date: 1930-02-01` and `death_date: 2010-05-01`
- **THEN** a read in any later year gives the age at death as 80

#### Scenario: A death known only by an upper bound
- **WHEN** a page has a birth date and `death_date_precision: on_or_before`
- **THEN** a read shows that the death came by that date and gives no age

### Requirement: A Stated Age Gives A Proposed Birth Date
`edit_note` SHALL accept an age in years with the day on which it was true, and SHALL return the birth date that follows from it, with precision `about_year` and the exact call that saves it. An age worked out from the proposed date on the stated day SHALL equal the stated age. It SHALL write nothing. The server SHALL NOT search text for ages.

#### Scenario: An age from a dated sentence
- **WHEN** a caller sends age 12, true on 3 May 2024
- **THEN** the reply proposes `birth_date: 2011-01-01` with `about_year`, and the page is unchanged
- **AND** with that date saved, a read on 3 May 2024 gives about 12

#### Scenario: An age without its day
- **WHEN** a caller sends an age and no day
- **THEN** the call is refused, and the message asks for the day on which the age was true

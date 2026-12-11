## ADDED Requirements

### Requirement: A link inside an object field is projected as a link

Link projection SHALL project a link that an object field holds, directly or in an array of objects, as a top-level link, whatever the SQL mode's setting. A member whose page the reader may not see SHALL be left out, and an array element SHALL keep its position. Such a field SHALL count as a link field for filters, sorts, rollups and the link index's warm-up refusals.

#### Scenario: A withheld page behind an object member

- **WHEN** a row's object field holds `{"n": 1, "page": "[[Private/Plan]]"}` and the reader may not see that page
- **THEN** a Records query returns the object as `{"n": 1}` to that reader

#### Scenario: A filter on such a field

- **WHEN** a caller filters on an object field that holds a link
- **THEN** the query follows its own link-field rule: the version 1 query grammar refuses it, and the flat Records query refuses it only while the link index warms

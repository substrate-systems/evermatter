## ADDED Requirements

### Requirement: A total never reads text as a number

`sum`, `avg` and `total` SHALL refuse a text argument that is not wholly a number with `QUERY_SQL_INVALID` and a repair. `sum` and `total` SHALL skip a blank text, and `avg` SHALL refuse it. A row that the call's own FILTER leaves out SHALL NOT count as read. The served contract SHALL say that arithmetic that a statement does itself on text is not checked.

#### Scenario: A time in the column

- **WHEN** a caller sends `SELECT sum(length) FROM "Runs"` and one `length` holds `1:30:00`
- **THEN** the call returns `QUERY_SQL_INVALID` with a repair, and no total

#### Scenario: A blank cell

- **WHEN** the column holds `4` and a blank text
- **THEN** `sum(length)` answers 4, and `avg(length)` returns `QUERY_SQL_INVALID`

#### Scenario: A window total with its own filter

- **WHEN** a caller sends `sum(length) FILTER (WHERE length <> 'unknown') OVER (ORDER BY id)` and one `length` holds `unknown`
- **THEN** each row carries the total of the other values so far

#### Scenario: Arithmetic in the statement

- **WHEN** a caller sends `sum(length * 1.0)` over a text column
- **THEN** SQLite's own conversion applies, as the served contract says

### Requirement: The check on totals never shows

The check on totals SHALL NOT change a relation name, a declared column, an alias or a result name that the caller reads. A result column, a query plan and a message SHALL show the caller's own text. No name in a statement SHALL end the request with an exception.

#### Scenario: A collection whose title reads like a total

- **WHEN** a caller selects from a collection titled `Running total (km)`
- **THEN** the statement reads that collection

#### Scenario: An alias that reads like a total

- **WHEN** a statement names `sum(minutes)` as `Total (min)` and orders by `"Total (min)"`
- **THEN** the rows come back in that order under that name

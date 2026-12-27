## ADDED Requirements

### Requirement: A total refuses a direct argument that is text and no number

`sum`, `avg` and `total` SHALL refuse a text argument that is not wholly a number with `QUERY_SQL_INVALID`. They SHALL skip a blank text: over blanks alone `sum` and `avg` answer NULL and `total` answers 0.0. A row that the call's own FILTER leaves out SHALL NOT count as read. The served contract SHALL say that arithmetic that a statement does itself on text, and `min`, `max` and comparisons over text, are not checked.

#### Scenario: A time in the column

- **WHEN** a caller sends `SELECT sum(length) FROM "Runs"` and one `length` holds `1:30:00`
- **THEN** the call returns `QUERY_SQL_INVALID` with a repair, and no total

#### Scenario: A blank cell

- **WHEN** the column holds `4` and a blank text
- **THEN** `sum(length)`, `avg(length)` and `total(length)` each answer 4

#### Scenario: A window total with its own filter

- **WHEN** a caller sends `sum(length) FILTER (WHERE length <> 'unknown') OVER (ORDER BY id)` and one `length` holds `unknown`
- **THEN** each row carries the total of the other values so far

#### Scenario: Arithmetic in the statement

- **WHEN** a caller sends `sum(length * 1.0)` over a text column
- **THEN** SQLite's own conversion applies, as the served contract says

### Requirement: The refusal of a total names what to repair

The refusal SHALL give the total that failed as the caller wrote it, with a long one cut. In a statement with a compound SELECT that orders by a total, it MAY give each total of that function. For a total in the caller's own statement, the repair SHALL start with reading the distinct values of the column. A total inside a saved view SHALL be named by the name of the view that holds it, also when another view reads that one, and nothing else of a view's statement SHALL show.

#### Scenario: Several totals in one statement

- **WHEN** a statement has `sum(minutes)` and `avg(length)`, and only `length` holds text that is not a number
- **THEN** the refusal names `avg(length)`

#### Scenario: A saved view with such a total

- **WHEN** a saved view totals text that is not a number in one of its columns
- **THEN** each statement for which SQLite computes that total is refused until the view is repaired, also one that reads another column, and the refusal names the view

### Requirement: The check on totals never shows

A statement that runs without the check, whose totals read no text that is not a number and that stays within its time limit with the check too SHALL give the same names and values with it, unless its answer hangs on a row order that it leaves open or the next requirement refuses a name in it. The check SHALL NOT show in a result, a plan or a message, and no name SHALL cause an exception.

#### Scenario: A collection whose title reads like a total

- **WHEN** a caller selects from a collection titled `Running total (km)`
- **THEN** the statement reads that collection

#### Scenario: A name that is the text of a total

- **WHEN** a statement reads `"sum(minutes)"` from a subquery that has `sum(minutes)` without an alias
- **THEN** it reads that column

### Requirement: A name that the check could change is refused

Where the check could change what a name means, the call SHALL return `QUERY_SQL_INVALID` with the repair to name the total with `AS`. A save and a dry run of that statement SHALL return the same.

#### Scenario: A compound that orders by the name of a later SELECT

- **WHEN** a caller saves a UNION that is ordered by `"sum(minutes)"`, a name that only its second SELECT gives, while its first SELECT has `sum(minutes)` without an alias
- **THEN** nothing is saved, and the refusal says to name that total with `AS`

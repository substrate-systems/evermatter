## ADDED Requirements

### Requirement: A total refuses a direct argument that is text and no number

`sum`, `avg` and `total` SHALL refuse a text argument that is not wholly a number with `QUERY_SQL_INVALID`. `avg` SHALL refuse a blank text too, and `sum` and `total` SHALL read it as nothing. A row that the call's own FILTER leaves out SHALL NOT count as read. The served contract SHALL say that arithmetic that a statement does itself on text, and `min`, `max` and comparisons over text, are not checked.

#### Scenario: A time in the column

- **WHEN** a caller sends `SELECT sum(length) FROM "Runs"` and one `length` holds `1:30:00`
- **THEN** the call returns `QUERY_SQL_INVALID` with a repair, and no total

#### Scenario: A blank cell

- **WHEN** the column holds `4` and a blank text
- **THEN** `sum(length)` answers 4, and `avg(length)` is refused with the repair that leaves the blank out

#### Scenario: Arithmetic in the statement

- **WHEN** a caller sends `sum(length * 1.0)` over a text column
- **THEN** SQLite's own conversion applies, as the served contract says

### Requirement: The refusal of a total names what to repair

The refusal SHALL name the kind of total that failed. For text that is not a number, its repair SHALL start with reading the distinct values of the column. When the statement reads a saved view, the refusal SHALL say that the total stands in the statement or its saved views, and nothing of a view's statement SHALL show.

#### Scenario: Several totals in one statement

- **WHEN** a statement has `sum(minutes)` and `avg(length)`, and only `length` holds text that is not a number
- **THEN** the refusal names `avg()`

#### Scenario: A saved view with such a total

- **WHEN** a saved view totals text that is not a number in one of its columns
- **THEN** each statement for which SQLite computes that total is refused until the view is repaired

### Requirement: The look at totals never changes an answer

The rows of a reply SHALL come from the caller's own statement, unchanged, on SQLite's own functions. The look for text SHALL run before it, on the same copies and the same time limit, and its rows SHALL be thrown away. A statement whose totals read no text that is not a number SHALL give the names, values and order that SQLite gives.

#### Scenario: A name that is the text of a total

- **WHEN** a statement orders by `"sum(minutes)"`, the alias of another of its columns
- **THEN** the rows come in the order that SQLite gives

### Requirement: A total that nobody looked at says so

The look does not cover a window total whose frame can hold no row: one with FILTER, EXCLUDE or an explicit frame other than from the first row to the current one. The reply to such a statement SHALL carry a `note` that its totals were not checked for text.

#### Scenario: The rows before the current one

- **WHEN** a caller sends `sum(length) OVER (ORDER BY id ROWS BETWEEN 2 PRECEDING AND 1 PRECEDING)`
- **THEN** the reply holds SQLite's rows and the note

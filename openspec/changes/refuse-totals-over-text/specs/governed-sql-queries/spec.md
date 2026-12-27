## ADDED Requirements

### Requirement: A total refuses a direct argument that is text and no number

In a statement that the look for text covers, `sum`, `avg` and `total` SHALL refuse a text argument that is not wholly a number with `QUERY_SQL_INVALID`. `avg` SHALL refuse a blank text too, and `sum` and `total` SHALL read it as 0, as SQLite does. A row that the call's own FILTER leaves out SHALL NOT count as read. The served contract SHALL say that arithmetic that a statement does itself on text, and `min`, `max` and comparisons over text, are not checked.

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

The refusal SHALL name the kind of total that failed. For text that is not a number, its repair SHALL start with reading the distinct values of the column. When only a saved view can hold the total, the refusal SHALL say so and ask to repair the view. Nothing of a view's statement and no stored value SHALL show.

#### Scenario: Several totals in one statement

- **WHEN** a statement has `sum(minutes)` and `avg(length)`, and only `length` holds text that is not a number
- **THEN** the refusal names `avg()`

#### Scenario: A saved view with such a total

- **WHEN** a saved view totals text that is not a number in one of its columns
- **THEN** each statement for which SQLite computes that total is refused until the view is repaired

### Requirement: The look at totals never changes an answer

The rows of a reply SHALL come from the caller's own statement, unchanged, on SQLite's own functions. The look for text SHALL run before it on the same copies, with at most a third of the time that is left. An answered statement SHALL give the names, values and order that SQLite gives.

#### Scenario: A name that is the text of a total

- **WHEN** a statement orders by `"sum(minutes)"`, the alias of another of its columns
- **THEN** the rows come in the order that SQLite gives

#### Scenario: A look that takes too long

- **WHEN** the look for text does not finish in its share of the time
- **THEN** the statement still runs and answers, with the note that its totals were not checked

#### Scenario: A total of nothing beside a total over text

- **WHEN** a condition on `total(days)` over no row keeps a statement from its `sum(length)` over text
- **THEN** the look can still refuse the statement, because Python gives NULL for a total over no row

### Requirement: A total that nobody looked at says so

The reply SHALL carry a `note` that the totals of a statement were not checked for text, and how to look for it, when the look did not finish, when its rows differ from those of the answer by more than rounding, or when a window total can have a frame without a row. Two results that agree MAY hide a text that SQLite read as 0 behind such a condition.

#### Scenario: The rows before the current one

- **WHEN** a caller sends `sum(length) OVER (ORDER BY id ROWS BETWEEN 2 PRECEDING AND 1 PRECEDING)`
- **THEN** the reply holds SQLite's rows and the note

#### Scenario: A moving average

- **WHEN** a caller sends `avg(length) OVER (ORDER BY id ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)` and one `length` holds `45 min`
- **THEN** the call returns `QUERY_SQL_INVALID`

#### Scenario: A look that read other rows

- **WHEN** a statement sums `length` over the runs for which `total(days)` over their injuries is 0
- **THEN** the reply is refused for the text or carries the note

### Requirement: Certain words leave a window total without a look

In a statement with a window total, or in a saved view that it reads, the words `FILTER`, `EXCLUDE`, `PRECEDING` and `FOLLOWING` SHALL count as a frame that can have no row, wherever they stand outside a frame that holds the current row. The look then leaves out each total of the statement, and the reply SHALL carry the note.

#### Scenario: The word is a value

- **WHEN** a statement has a running total and compares a column with `'filter'`
- **THEN** the reply holds SQLite's rows and the note

## ADDED Requirements

### Requirement: An item that ends takes the third mark
An open plan item ends when it has an end, no start, and a due day that is later than its end and not past. When such an item qualifies for a mark and is not among the two nearest, the third mark SHALL go to it. When several qualify, the day's draw SHALL choose among them. When none does, the draw SHALL choose as before.

#### Scenario: A voucher in a busy week
- **GIVEN** a plan with two tasks due on each day, and a voucher to act on in five days whose last day is two weeks later
- **WHEN** the owner recalls anything on any day of that week
- **THEN** the voucher is marked

#### Scenario: Two things that end
- **GIVEN** two such items that are not among the two nearest
- **WHEN** the owner recalls on different days
- **THEN** the third mark goes to one of the two on each day

### Requirement: The smallest agenda still names what is marked
When a reply has no room for the marked rows, the agenda SHALL keep one line that names at most three marked items, each by its shortened title and its day.

#### Scenario: A small reply
- **WHEN** a caller asks for a reply that leaves the agenda only its counts
- **THEN** the counts stand beside one line that names the marked items

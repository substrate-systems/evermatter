## ADDED Requirements

### Requirement: A label or a column with one meaning is read

Evermatter SHALL carry out a request in which a label or a column name leads to exactly one known name that the caller may see, through case, space, hyphen, underscore, a declared alias, a plural that the vocabulary registry does not except, or one typing slip. The reply SHALL name the reading. An id, a key, a title, a number, a date, an argument name, SQL text, a privacy class and each input of a deletion SHALL match exactly.

#### Scenario: A column has a slip

- **WHEN** a query asks a collection for the column "recieved_on" and only "received_on" is one slip away
- **THEN** the query answers with "received_on" and the reply names that column

#### Scenario: Two columns are equally near

- **WHEN** a query names a column that is one slip away from two columns
- **THEN** the query is refused and the reply names both columns

#### Scenario: The only other candidate is withheld

- **WHEN** a name is near one visible name and one name that the caller may not see
- **THEN** the reply does not show that the withheld name exists

#### Scenario: An id has a slip

- **WHEN** an edit names the row "INV-1041" and only "INV-1042" exists
- **THEN** the edit is refused and no row changes

### Requirement: A query accepts each field that its replies show

A query SHALL accept, as a column to return, to sort by and to filter on, each field that the replies of the same collection show on a row.

#### Scenario: A reply shows a field that the collection does not declare

- **WHEN** the rows of a reply carry "id" and the next query names "id" as a column
- **THEN** the query answers and each row carries its "id"

### Requirement: A call is counted by the outcome that its result states

The service SHALL count each tool call once as `done`, `partial`, `preview`, `accepted`, `not_done` or `unknown`, read from the result before the reply is shortened. The count SHALL hold the tool and the outcome and no content.

#### Scenario: A reply reports a failed save

- **WHEN** a tool returns a reply without an error and the result says that the save failed
- **THEN** the call is counted as `not_done`

#### Scenario: A save waits in the queue

- **WHEN** a save is accepted and not yet committed
- **THEN** the call is counted as `accepted` and not as `done`

#### Scenario: The commit cannot be proved

- **WHEN** the result says that the outcome is not known
- **THEN** the call is counted as `unknown`

### Requirement: A kind of failure closes on proof

A kind of failure SHALL close only when its repair is released, a test fails without the repair, and seven days of use show requests of that sort and no new case. It SHALL open again with the first new case of the same cause, also under another message.

#### Scenario: Nobody made such a request

- **WHEN** seven days pass without a request that could show the failure
- **THEN** the kind stays open

#### Scenario: The same cause returns under another message

- **WHEN** a new case has the same cause and another error message
- **THEN** the kind opens again

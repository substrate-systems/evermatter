## ADDED Requirements

### Requirement: A query column with one meaning is read

A query SHALL answer when a column name in it leads to exactly one column that the caller may see, through case, space, hyphen, underscore, a declared alias, a plural or one typing slip. The reply SHALL name the column that was used when the name had a slip. Every other input resolves as its own specification says, and this requirement adds no reading to it.

#### Scenario: A column has a slip

- **WHEN** a query asks a collection for the column "recieved_on" and only "received_on" is one slip away
- **THEN** the query answers with "received_on" and the reply names that column

#### Scenario: Two columns are equally near

- **WHEN** a query filters on a column name that is one slip away from two columns
- **THEN** the query is refused and the reply names both columns

#### Scenario: The only other candidate is withheld

- **WHEN** a name is near one visible column and one column that the caller may not see
- **THEN** the reply does not show that the withheld column exists

#### Scenario: Two real names are one letter apart

- **WHEN** a query filters on the column "contact" and the collection has only "contract"
- **THEN** the query is refused and the reply names "contract" as the nearest column

### Requirement: An unknown column to return does not refuse a plain query

When a name in the `columns` of a plain query has no reading, the query SHALL answer with the other columns. The first line of each page of the reply SHALL say which name is no column that the caller can read, and SHALL list only columns that the caller can read. A withheld column SHALL read exactly as an unknown one.

#### Scenario: One of three columns is unknown

- **WHEN** a query asks for the columns "status", "title" and "severity" and the collection has no "title"
- **THEN** each row carries "status" and "severity", and the first line says that "title" is no column that the caller can read and lists the columns that are

#### Scenario: The answer has a second page

- **WHEN** the caller asks for the next page of that answer
- **THEN** the first line of that page says the same about "title"

#### Scenario: A column to return is withheld

- **WHEN** a query asks for a column that the caller may not see
- **THEN** the reply is the same as for a column that does not exist

### Requirement: An unknown column in any other position refuses the query

A query SHALL be refused when no name in its `columns` has a reading, or when an unknown name stands in any other position, such as a filter, a sort, a date range, a grouping or an aggregate. Typed queries, SQL and reference paths SHALL keep the refusals that their own specifications state.

#### Scenario: The unknown name stands in a filter

- **WHEN** a query filters on "title" and the collection has no "title"
- **THEN** the query is refused and the reply names the columns that the caller can read

### Requirement: A typing slip in a column name has a narrow definition

Two neighbouring letters exchanged SHALL count as a slip only in a word of at least six letters. One letter added or left out SHALL count as a slip only in a word of at least nine letters. A changed letter, another first letter and any difference in a digit MUST NOT count as a slip.

#### Scenario: A letter is missing in a long word

- **WHEN** a query names the column "measurment" and only "measurement" is near
- **THEN** the query answers with "measurement" and the reply names that column

#### Scenario: A digit differs

- **WHEN** a query filters on the column "quarter_1" and the collection has only "quarter_2"
- **THEN** the query is refused

### Requirement: A query accepts the id that its replies show

A query SHALL accept the id of a row as a column to return and to filter on, under the name that the replies of the same collection show it. A field that the service derives from the history of a page, such as the time of its last change, stays outside this requirement.

#### Scenario: The next query names the id

- **WHEN** the rows of a reply carry "id" and the next query names "id" as a column
- **THEN** the query answers and each row carries its "id"

#### Scenario: The collection has a field with that name

- **WHEN** a collection declares its own field "id" and its replies show the id of the row as "row_id"
- **THEN** "id" means the declared field and "row_id" means the id of the row

### Requirement: A listed read takes its one field under a longer or shorter name

Each read on a closed list SHALL take the one field that it needs from an argument whose name adds words to the field's name or leaves some out. The field SHALL be absent, and exactly one argument SHALL be unknown and hold a text, with no other text or list in the call. The reply SHALL say how the name was read. When the value names nothing that exists, the reply SHALL be the ordinary refusal, which names the right field.

#### Scenario: A longer name

- **WHEN** `media.preview` is called with "file_path" alone and the file exists
- **THEN** the read answers, and the reply says that "file_path" was read as "path"

#### Scenario: The value names nothing

- **WHEN** `media.preview` is called with "file_path" and no such file exists
- **THEN** the call is refused as before, and the refusal names "path"

### Requirement: A read joins the list only when a misread name cannot mislead

A read SHALL be on the closed list only when it cannot run without one field, writes, previews and queues nothing, and refuses a value that names nothing.

#### Scenario: A read that answers that nothing was found

- **WHEN** a read that answers "nothing found" gets its field under another name
- **THEN** the call is refused, because the agent would take the answer for a fact

### Requirement: Every other unknown argument name stays refused

A name that differs from a field of the operation only by spelling, and a name that any operation or tool takes, SHALL stay refused, except a second name that the tool itself declares for the field. An operation that writes, queues a write or previews a write MUST NOT read an argument under another name.

#### Scenario: Another spelling

- **WHEN** `media.preview` is called with "paths"
- **THEN** the call is refused, and the refusal names "path"

#### Scenario: A preview of a write

- **WHEN** `files.reclassify` is called with "file_path"
- **THEN** the call is refused

### Requirement: A call is counted by the outcome that its result states

The service SHALL count each tool call once as `done`, `partial`, `preview`, `accepted`, `not_done` or `unknown`, read from the result of this call's own work before the reply is shortened. A read that leaves out a column that the caller asked for SHALL count as `partial`. A read that returns one page of its answer and a committed save whose acknowledgement is uncertain SHALL count as `done`. The count SHALL hold the tool and the outcome and no content.

#### Scenario: A reply reports a failed save

- **WHEN** a tool returns a reply without an error and the result says that the save failed
- **THEN** the call is counted as `not_done`

#### Scenario: A reply reads the state of an earlier save

- **WHEN** a call asks for the state of an earlier save and the answer is that the save failed
- **THEN** the call is counted as `done`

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

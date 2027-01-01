## ADDED Requirements

### Requirement: A refusal stands on a declared ground

Evermatter SHALL refuse an input only on one of these grounds: `unseen_change`, `weaker_privacy`, `two_meanings`, `needs_person`, `missing_fact`, `not_possible` or `temporary`. Each refusal code SHALL declare its ground in one data file.

#### Scenario: A new refusal code has no ground

- **WHEN** a change adds a refusal code that the data file does not list
- **THEN** the guard test fails and names the code and the seven grounds

#### Scenario: The list of codes that are not yet judged grows

- **WHEN** a change adds a code to the list of codes that are not yet judged
- **THEN** the guard test fails

### Requirement: An input with one meaning is accepted

Evermatter SHALL carry out a request when a label, field, column or id in it differs from a known one only by case, space, hyphen, underscore, plural or a declared alias, or is one typing slip away from exactly one known thing. The reply SHALL name the reading when it differs by more than spelling. Evermatter MUST NOT choose a weaker privacy class, a date, a verdict or a person in this way.

#### Scenario: A label stands in the plural

- **WHEN** a save names the kind "recipes" and only the kind "recipe" exists
- **THEN** the save is carried out under "recipe"

#### Scenario: A column has a slip

- **WHEN** a query asks a collection for the column "recieved_on" and only "received_on" is one slip away
- **THEN** the query answers with "received_on" and the reply names that column

#### Scenario: Two columns are equally near

- **WHEN** a query names a column that is one slip away from two columns
- **THEN** the query is refused on the ground `two_meanings` and the reply names both columns

#### Scenario: A privacy class is misspelt

- **WHEN** a save names a privacy class that is not known
- **THEN** the save is never carried out under a weaker class than the strictest one that the input can mean

### Requirement: A read answers with what fits

A read SHALL NOT be refused because its answer is larger than a limit. It SHALL return the part that fits, say that the answer is incomplete, and give the call that returns the rest.

#### Scenario: A recall finds more than its limit

- **WHEN** the caller sets a small limit and the matching lines need more space
- **THEN** the reply holds the best lines that fit, says that more exist, and gives the next call

### Requirement: A temporary fault is retried before it is reported

Evermatter SHALL retry a fault that can clear by itself within the time budget of the request. When the budget ends, the reply SHALL say whether anything was saved and when to send the request again.

#### Scenario: The store is busy for a moment

- **WHEN** the store is busy at the first attempt and free before the budget ends
- **THEN** the caller receives the result and no error

#### Scenario: The store stays busy

- **WHEN** the store is busy until the budget ends
- **THEN** the reply says that nothing was saved, or that the save was accepted, and never leaves this open when the service knows it

### Requirement: A reply to a save states its outcome

Each reply to a save SHALL state one of four outcomes: done, not done, accepted or not known. A save whose outcome is not known MUST NOT be reported as done.

#### Scenario: The commit cannot be confirmed

- **WHEN** the service cannot prove that a save was committed
- **THEN** the reply says that the outcome is not known and how to find out

### Requirement: Calls are counted by their outcome

The service SHALL count each tool call as `done`, `accepted`, `not_done` or `unknown`, read from the result and not from the fact that a reply was returned. The count SHALL hold the tool, the outcome and the refusal code, and no content. The service SHALL count the end of an accepted save once.

#### Scenario: A reply reports a failed save

- **WHEN** a tool returns a reply without an error and the reply says that the save failed
- **THEN** the call is counted as `not_done`

#### Scenario: An accepted save is carried out later

- **WHEN** a save was accepted and the queue commits it
- **THEN** its end is counted once as `done`

### Requirement: A kind of failure closes on proof

A kind of failure SHALL close only when its repair is released, a test fails without the repair, and a count over seven days of use finds no new case. It SHALL open again with the first new case.

#### Scenario: The kind was not used

- **WHEN** seven days pass without any request that could show the failure
- **THEN** the kind stays open

#### Scenario: The same cause returns under another message

- **WHEN** a new case has the same cause and another error message
- **THEN** the kind opens again

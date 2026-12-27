## ADDED Requirements

### Requirement: A person connects a source account in Home

On Cloud, a source row with `ownership` SHALL fetch only the account of a live connection of that cell and provider. A connection SHALL come only from a check of the provider's token that the signed-in person enters in Home. The service SHALL discard the token after the check. No tool SHALL take the token, and no reply, log, row, backup or export SHALL hold it.

#### Scenario: A refresh before the account is connected
- **WHEN** the owner calls `refresh_source` on Cloud and no connection is live
- **THEN** the call refuses, fetches nothing, and gives the address in Home where the account is connected

#### Scenario: The provider refuses the token
- **WHEN** the provider answers that the token is not valid, or gives no answer
- **THEN** Home makes no connection and says which of the two happened, without the token

#### Scenario: The collection names another account
- **WHEN** the connected collection names an account that the connection does not name
- **THEN** the refresh refuses and fetches nothing

### Requirement: An ended connection stays ended

The state of a connection SHALL live outside the cell. The broker SHALL confirm that a connection is live before a fetch, and MAY keep that answer for five minutes. When it cannot ask, an earlier yes SHALL count for at most one hour more. No restore, copy or move of a vault SHALL make an ended connection live again.

#### Scenario: A person disconnects the account
- **WHEN** the owner disconnects the account in Home
- **THEN** no fetch goes out after five minutes, the schedule stops, and the saved rows stay

#### Scenario: The same cell is restored
- **WHEN** a vault from before a disconnect is restored to its own cell
- **THEN** the next scheduled or requested refresh fetches nothing and gives the address in Home

#### Scenario: The account is connected again
- **WHEN** the owner connects the account again after a disconnect
- **THEN** a permit of the earlier connection stays refused

#### Scenario: A permit is used for something else
- **WHEN** a cell sends the permit for a list, a file or a link, or one of those grants for a fetch
- **THEN** the broker refuses it and sends nothing

#### Scenario: The provider no longer knows the account
- **WHEN** the provider answers that the account does not exist
- **THEN** the schedule stops and the reply sends the owner to Home

### Requirement: Cells take turns at a source

The broker SHALL pace all cells together at the row's interval. A person's own request SHALL go before a scheduled one, and at most three in a row while a scheduled one waits. Cells SHALL take turns page by page. A request that cannot go out within the wait limit SHALL get the seconds to wait. The row SHALL declare the default and the shortest cadence on Cloud.

#### Scenario: Schedules of many cells are due together
- **WHEN** more scheduled runs are due than the provider's pace allows
- **THEN** each waits as the broker says, runs again after that time, and counts no failure

#### Scenario: People ask without a pause
- **WHEN** requests of people fill the queue
- **THEN** a waiting scheduled request goes out after at most three of them

#### Scenario: One cell asks for many pages
- **WHEN** one cell fetches ten pages while another cell asks for one
- **THEN** the other cell waits for at most one of those pages

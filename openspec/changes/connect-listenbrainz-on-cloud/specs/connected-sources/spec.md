## ADDED Requirements

### Requirement: A person connects a source account in Home

On Cloud, a source row with `ownership` SHALL fetch only the account of a live connection of that person and provider. A connection SHALL come only from a check of the provider's token that the signed-in person enters in Home. The service SHALL discard the token after the check. No tool SHALL take the token, and no reply, log, row, backup or export SHALL hold it.

#### Scenario: A refresh before the account is connected
- **WHEN** the owner calls `refresh_source` on Cloud and no connection is live
- **THEN** the call refuses, fetches nothing, and gives the address in Home where the account is connected

#### Scenario: The provider refuses the token
- **WHEN** the provider answers that the token is not valid, or gives no answer
- **THEN** Home makes no connection and says which of the two happened, without the token

#### Scenario: The connection cannot be looked up
- **WHEN** the platform cannot tell whether a connection is live
- **THEN** the reply is `retry_later` and does not say that the account is not connected

#### Scenario: The collection names another account
- **WHEN** the connected collection names an account that the connection does not name
- **THEN** the refresh refuses and fetches nothing

#### Scenario: The person has a new account name
- **WHEN** the owner confirms in Home that the connected account is the recorded one under a new name
- **THEN** the collection follows the new name, and its rows stay

#### Scenario: The account belongs to another listener
- **WHEN** the owner answers in Home that the account is not the recorded one under a new name
- **THEN** Home makes no connection, and an earlier connection stays live

#### Scenario: An agent tries to change the account
- **WHEN** a tool call names another account than the connection's
- **THEN** the call refuses and says that the account is changed in Home

### Requirement: Connecting starts the refresh

When the owner connects an account in Home, the service SHALL start a refresh and its schedule without a further request. A new connection SHALL start a schedule again that stopped because its connection ended. Home SHALL say how far back the first refresh reaches.

#### Scenario: A first connection
- **WHEN** the owner connects an account and the vault holds no collection for it
- **THEN** the newest plays are saved, a schedule is on, and Home names the import for older plays

#### Scenario: A connection after a disconnect
- **WHEN** the owner connects the same account again
- **THEN** the stopped schedule runs again on the same collection

#### Scenario: The cell cannot take the call
- **WHEN** the cell is stopped or gives no answer after the connection is made
- **THEN** Home says that the fetch has not started and offers to start it again

#### Scenario: The vault has a low engagement level
- **WHEN** the owner connects an account and the vault refuses automatic collections
- **THEN** the collection is made, because the owner asked for it

### Requirement: An ended connection stays ended

The state of a connection SHALL live outside the cell. The broker SHALL confirm that a connection is live before a fetch, and MAY keep a yes for five minutes. When it cannot ask, it SHALL fetch nothing and name a time to wait. No restore, copy or move of a vault SHALL make an ended connection live again.

#### Scenario: A person disconnects the account
- **WHEN** the owner disconnects the account in Home
- **THEN** no fetch goes out after five minutes, the schedule stops, and the saved rows stay

#### Scenario: The same cell is restored
- **WHEN** a vault from before a disconnect is restored to its own cell
- **THEN** the next scheduled or requested refresh fetches nothing and gives the address in Home

#### Scenario: An earlier connection is used
- **WHEN** a cell sends the identifier of a connection that a newer one replaced
- **THEN** the broker fetches nothing

#### Scenario: A cell names an account or a cell
- **WHEN** a request for a fetch carries an account, a cell or another unknown field
- **THEN** the broker refuses it and fetches nothing

#### Scenario: The provider no longer knows the account
- **WHEN** the provider answers that the account does not exist
- **THEN** the schedule stops and the reply sends the owner to Home

### Requirement: Cells take turns at a source

The broker SHALL pace all cells together at the row's interval, and cells SHALL take turns request by request. A request that cannot go out within the time that its refresh has left SHALL get the seconds to wait. A scheduled run that waits so SHALL run again after that time and count no failure. The row SHALL declare the default and the shortest cadence on Cloud.

#### Scenario: Schedules of many cells are due together
- **WHEN** more scheduled runs are due than the provider's pace allows
- **THEN** each waits as the broker says, runs again after that time, and counts no failure

#### Scenario: One cell asks for many pages
- **WHEN** one cell fetches ten pages while another cell asks for one
- **THEN** the other cell waits for at most one of those pages

#### Scenario: A refresh is cut short
- **WHEN** the queue leaves no time for the next page
- **THEN** the fetched pages are saved, and the reply says that more follows and when

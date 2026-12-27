## MODIFIED Requirements

### Requirement: The first refresh connects a collection

`refresh_source` SHALL take `connection: {provider, account?}`. When no collection holds a saved import named after the provider, the call SHALL need `account`, or on Cloud a live connection. It SHALL connect the collection with the row's template title, else a new collection from the template. The connected collection SHALL hold `imports.<provider>` with the row's format, mapping and `connection: {provider, account}`.

#### Scenario: The first call creates the collection
- **WHEN** a vault has no plays collection and an agent calls `refresh_source` with `{provider: listenbrainz, account: <name>}`
- **THEN** the service creates the collection from the row's template, saves the import with its connection, and imports the fetched listens

#### Scenario: An existing collection is adopted
- **WHEN** a collection with the template's title, natural key and mapped field types already exists
- **THEN** the service adds the saved import and a descending index on the cursor field to that collection in one revise, and imports into it, without a new collection

#### Scenario: The collection changes during adoption
- **WHEN** another change revises the collection after the refresh read its manifest and before the refresh's revise
- **THEN** the store refuses the refresh's revise as stale, the other change is kept, and the reply says to refresh again

#### Scenario: The collection already has a saved import of that name
- **WHEN** the collection holds the person's own saved import named after the provider
- **THEN** the refresh refuses with `CONNECTED_SOURCE_IMPORT_TAKEN`, changes nothing, and names the rename that frees the name

#### Scenario: The first call on Cloud
- **WHEN** a connection is live, no collection exists and the owner calls `refresh_source` without `account`
- **THEN** the collection is connected to the account of the live connection

### Requirement: Cloud needs an ownership proof first

A source row that is `on` in the `hosted` or `business` column SHALL declare an `ownership` attribute with a value that the service implements. The pack loader SHALL refuse such a row without it, because a Cloud cell must prove that the account belongs to the caller. A destination row names no account and SHALL need no proof.

#### Scenario: A source row is on for Cloud
- **WHEN** a source row is `on` in the `hosted` column and declares no `ownership`
- **THEN** loading the pack fails and names the missing attribute

#### Scenario: A destination row is on for Cloud
- **WHEN** a destination row is `on` in the `hosted` column
- **THEN** the pack loads

### Requirement: Connecting follows the capture setting

A new collection and a manifest revision SHALL follow the vault's capture setting, unless the owner connected the account in Home. When the setting refuses, the call SHALL answer with the drafted call and write no row. A collection that lacks a mapped field SHALL refuse with the fields it lacks. A collection whose natural key or mapped field types differ from the template's SHALL refuse with `CONNECTED_SOURCE_FIELDS_MISMATCH`.

#### Scenario: The capture setting refuses a new collection
- **WHEN** the capture setting refuses automatic creation
- **THEN** the reply carries the drafted create call and no collection or row is written

#### Scenario: The owner connected the account in Home
- **WHEN** the capture setting refuses automatic creation and the owner connects the account in Home
- **THEN** the collection is created and the first plays are saved

### Requirement: A connected collection keeps its account

A later call SHALL find the collection by its saved import and need no `account`. Another `account` SHALL refuse with `CONNECTED_SOURCE_ACCOUNT_CHANGED`, fetch nothing, and name the revise that changes the connection. On Cloud it SHALL name Home instead, and the collection SHALL take a new account name only when the owner confirmed it there. Names that differ only in letter case SHALL be one account when the source row says that the provider ignores case.

#### Scenario: A later call without an account
- **WHEN** a collection holds the saved import for ListenBrainz and an agent calls `refresh_source` with `{provider: listenbrainz}`
- **THEN** the service refreshes that collection for the connected account

#### Scenario: A different account
- **WHEN** an agent calls `refresh_source` with an account that differs from the connected one
- **THEN** the call refuses with `CONNECTED_SOURCE_ACCOUNT_CHANGED` and fetches nothing

#### Scenario: The same account in another letter case
- **WHEN** the row says that the provider ignores case, and the connected, named or live account differs from another only in letter case
- **THEN** the refresh goes on and the rows stay, and on Cloud the collection takes the provider's spelling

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
- **WHEN** the last connection, live or ended, names another account and the owner confirms in Home that the connected account is the recorded one under a new name
- **THEN** the collection follows the new name, and its rows stay

#### Scenario: The account belongs to another listener
- **WHEN** the owner answers in Home that the account is not the recorded one under a new name
- **THEN** Home makes no connection, and an earlier connection stays as it was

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

#### Scenario: The vault still keeps its collections as files
- **WHEN** Home sends its call to a vault whose collections are files
- **THEN** the call refuses with `CONNECTED_SOURCE_NEEDS_STORE`, stores no connection and no schedule, and says that the owner has nothing to do for the vault's move

#### Scenario: A file collection already has the title
- **WHEN** Home sends its call to a vault where a file collection holds the template's title
- **THEN** the call refuses with `CONNECTED_SOURCE_TITLE_TAKEN`, stores no connection and no schedule, and tells the owner to rename that collection

#### Scenario: Home sends its call again
- **WHEN** Home sends the same call for a connection whose schedule is saved
- **THEN** the schedule is due now again and keeps its cadence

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

### Requirement: The broker keeps an answer about a connection for a short time

The broker MAY keep an answer about a connection in memory for five minutes, with the account name and the cell. It SHALL keep no play, no token and no list of accounts, and no log line and no metric SHALL hold an account name or an identifier.

#### Scenario: A fetch has ended
- **WHEN** five minutes have passed after the last fetch for a connection
- **THEN** the broker holds nothing about that connection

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

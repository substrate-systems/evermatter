## MODIFIED Requirements

### Requirement: Cloud needs an ownership proof first

A source row that is `on` in the `hosted` or `business` column SHALL declare an `ownership` attribute with a value that the service implements. The pack loader SHALL refuse such a row without it, because a Cloud cell must prove that the account belongs to the caller. A destination row names no account and SHALL need no proof.

#### Scenario: A source row is on for Cloud
- **WHEN** a source row is `on` in the `hosted` column and declares no `ownership`
- **THEN** loading the pack fails and names the missing attribute

#### Scenario: A destination row is on for Cloud
- **WHEN** a destination row is `on` in the `hosted` column
- **THEN** the pack loads

### Requirement: A provider that is off here answers so

`refresh_source` and `deliver_list` SHALL take the deployment column from the link acquisition deployment setting. A row that is `off` in that column, or whose host that setting turns off, SHALL refuse with `CONNECTED_SOURCE_OFF` and say that the provider is not available on this service. A Cloud cell for which the platform has not switched the provider on SHALL give the same refusal. The call SHALL reach no provider and write nothing.

#### Scenario: A caller other than the owner
- **WHEN** a caller who is not the vault's owner calls `refresh_source` or `deliver_list`
- **THEN** the call refuses with `CONNECTED_SOURCE_OWNER_ONLY`, makes no request and writes nothing

#### Scenario: A Cloud cell is asked to refresh
- **WHEN** an agent calls `refresh_source` for ListenBrainz on a Cloud cell where the provider is off
- **THEN** the call refuses with `CONNECTED_SOURCE_OFF` and makes no request

#### Scenario: The platform has not switched the provider on for this cell
- **WHEN** an agent calls `deliver_list` on a Cloud cell that the platform's provider switch does not name
- **THEN** the call refuses with `CONNECTED_SOURCE_OFF` and no provider receives a request

#### Scenario: An unknown provider
- **WHEN** an agent names a provider that no row has, or a destination as a source
- **THEN** the call refuses with `CONNECTED_SOURCE_UNKNOWN` and lists the providers of the right role

## ADDED Requirements

### Requirement: A Cloud cell reaches a provider only through the platform

A Cloud cell SHALL send a provider request to the platform's broker and never to the provider. It SHALL send a provider key and the fields of the row's role, and nothing that names an address, a method or a header. No cell network policy SHALL gain a public address for this.

#### Scenario: A list is delivered from Cloud
- **WHEN** the owner of a cell with Soundiiz on calls `deliver_list` with a valid list
- **THEN** the broker sends one request to the row's address, and the reply equals the reply of a personal server

#### Scenario: A cell names its own address
- **WHEN** a request to the broker carries a URL, a host, a path or an unknown field
- **THEN** the broker refuses it and sends nothing

#### Scenario: The broker cannot be reached
- **WHEN** the cell gets no answer from the broker
- **THEN** the reply is `failed`, says whether the list may have gone out, and holds no internal address

#### Scenario: The broker restarts during a delivery
- **WHEN** the connection to the broker breaks after the cell sent a list
- **THEN** the cell sends the list no second time by itself, and the reply says that the list may have arrived

### Requirement: The broker builds the provider request itself

The broker SHALL build each provider request from its own shipped row. Before it sends anything, it SHALL validate every field again, its length and its number of values included. It SHALL return only the answer fields that the row names, and a link only on the provider's own host.

#### Scenario: A field is longer than the row allows
- **WHEN** a cell sends a track name above the length limit
- **THEN** the broker refuses the list and sends nothing

#### Scenario: An answer holds more than the link
- **WHEN** the provider's answer holds further fields, or a link on another host
- **THEN** the cell receives no further field and no such link

### Requirement: A delivery needs a grant for that list

The broker SHALL send a list only with a grant that the gateway signed for that cell and exactly those fields. It SHALL take each grant once, and SHALL refuse one that is expired, was issued before the broker started, or was made for another operation, cell or list. A cell SHALL never send its origin proof to the broker for this.

#### Scenario: The cell changes the list
- **WHEN** a cell sends a list that differs in one character from the list that the client sent
- **THEN** the broker refuses it and sends nothing

#### Scenario: A grant is sent twice
- **WHEN** a cell sends a second request with a grant that was used already
- **THEN** the broker refuses it and sends nothing

#### Scenario: A grant for something else
- **WHEN** a cell sends a list with a grant for a file or a link
- **THEN** the broker refuses it, and a grant for a list opens no file and no link

### Requirement: Provider requests stay within limits

A row that is on for Cloud SHALL declare its pace across all cells and its limits for one cell. The broker SHALL keep both, SHALL stay below the provider's documented limit, and SHALL cap the size of a request and of an answer. At a limit it SHALL send nothing and name the seconds to wait, and the call SHALL answer `retry_later`.

#### Scenario: Many cells deliver at once
- **WHEN** more cells deliver a list within a minute than the row's pace allows
- **THEN** each further call answers `retry_later` with a time to wait, and the provider gets no request for it

#### Scenario: A long list in a non-Latin script
- **WHEN** the owner delivers a list of the row's most tracks with ordinary titles in a non-Latin script
- **THEN** the list is delivered

#### Scenario: A list above the size limit
- **WHEN** the texts of a list together exceed the size limit
- **THEN** the call refuses before it sends anything and says to split the list

### Requirement: Provider traffic leaves no content behind

The broker SHALL keep no list, no answer, no account name and no import link after it has answered. Its logs and metrics SHALL hold only the provider key, the outcome and counts.

#### Scenario: A failed delivery
- **WHEN** a provider answers with an error that repeats the list
- **THEN** no reply, no log line and no metric holds the provider's text, and no log line and no metric holds a title or an artist

### Requirement: A person proves a source account once

On Cloud, a source row with `ownership` SHALL fetch only an account that a signed grant names for that cell and provider. The grant SHALL come from a check of the provider's token that the person enters in Home. The service SHALL discard the token after the check. No tool SHALL take the token as an argument, and no reply, log, backup or export SHALL hold it. The broker SHALL verify the grant for each fetch.

#### Scenario: A refresh without a proof
- **WHEN** the owner calls `refresh_source` on Cloud before the account is proven
- **THEN** the call refuses, fetches nothing, and gives the address in Home where the account is connected

#### Scenario: The collection names another account
- **WHEN** the connected collection names an account that the grant does not name
- **THEN** the refresh refuses and fetches nothing

#### Scenario: A person disconnects the account
- **WHEN** the owner disconnects the source
- **THEN** the grant and the schedule are removed, the saved rows stay, and the next refresh asks for the proof again

#### Scenario: A vault is restored to another cell
- **WHEN** a cell holds a grant that names a different cell
- **THEN** the broker refuses the fetch

### Requirement: A schedule on Cloud waits its turn

A scheduled run on Cloud SHALL be authorized by the account's grant. The broker SHALL serve a person's own request before a scheduled one, and SHALL pace all cells together at the row's interval. The row SHALL declare the default and the shortest cadence on Cloud.

#### Scenario: Schedules of many cells are due together
- **WHEN** more scheduled runs are due than the provider's pace allows
- **THEN** each waits as the broker says and runs later, and a person's own refresh is served first

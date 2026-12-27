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

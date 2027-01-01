## ADDED Requirements

### Requirement: An upload reply names a way on without the upload block

Every reply that opens an upload SHALL hold, right after its send step, one step for an app that has no shell, no network or no Evermatter skill. The step SHALL say that the file is not kept, and SHALL name a way to keep it that needs none of these. It SHALL hold no command and no script. Where the send step names a description of the request, the step SHALL address only an app that can send the file neither with the skill nor with a request of its own. The reply to a batch SHALL hold the step right after its one send step.

#### Scenario: An app with only the connector opens an upload

- **WHEN** an app without the Evermatter skill calls `save_source` with `upload`
- **THEN** the step after the send step says that the file is not kept yet and what the app does instead
- **AND** no field of the reply holds a command

#### Scenario: A picture cannot be sent

- **WHEN** the file of the call is a picture
- **THEN** the step also tells the app to save what the picture means

### Requirement: The way on is the Home page on Cloud

On Evermatter Cloud the step SHALL name three ways, in this order: a file that the app holds, passed in `files`; the whole text of a text file in the call; and the person's Home page for any other file. It SHALL hold the Home link in `home_url`, and SHALL say that the person chooses "Add files" there. It SHALL say that such a file is kept only when the filing reads `done`. For an Evidence upload it SHALL say that Home keeps the file as a Source.

#### Scenario: A file on a disk, on Cloud

- **WHEN** an app opens an upload on Evermatter Cloud
- **THEN** `home_url` holds the person's Home link, and the step names "Add files"

#### Scenario: A file that the app holds, on Cloud

- **WHEN** an app that holds a file handle calls `save_source`, `save_evidence` or `upload_files` and opens an upload
- **THEN** the first way that the step names is to pass that file in `files`

### Requirement: The Home link follows the request, and a refused folder gets it

The Home link SHALL use the address that the gateway names for the request, or the usual Home address when it names none. On Evermatter Cloud, the refusal of the `import` lane SHALL name the same link, and SHALL say that the person picks a folder on a computer.

#### Scenario: The gateway names an address

- **WHEN** the gateway names an address for a request that opens an upload
- **THEN** the Home link of the reply is on that address

#### Scenario: A folder, on Cloud

- **WHEN** an app asks for the `import` lane on Evermatter Cloud
- **THEN** the refusal names the Home link and says that a folder is picked on a computer

### Requirement: The way on is the ticket's page on a personal server

On a personal server the step SHALL give the reply's `page` link when the reply has one, and SHALL say that the file is kept only when the `status` step reads `saved`. A reply without a page SHALL say that this app cannot send the file, and SHALL name what keeps it: a file handle, or the text in the call. It SHALL also name the call that returns a page, unless the file goes in parts and is too large for that page. For a Source upload it SHALL say that this page keeps the file as proof.

#### Scenario: An Evidence ticket with a destination

- **WHEN** an app calls `upload_files` with the lane `evidence`, a scope and a category
- **THEN** the step after the send step gives the reply's `page` link

#### Scenario: A Source upload has no page

- **WHEN** an app calls `save_source` with `upload` on a personal server
- **THEN** the step says that this app cannot send the file, and names the file handle, the text and the call that returns a page
- **AND** it says that the page keeps the file as proof, not as a Source

#### Scenario: One file of a batch is too large for the page

- **WHEN** a batch with a destination holds a file that goes in parts
- **THEN** the step says that a ticket without a `page` is for a file that is too large for it

## MODIFIED Requirements

### Requirement: A person can send one file from a page

On a personal server, the reply to a destination ticket SHALL include a `page` step whose URL opens `/upload/send` with the ticket in the URL fragment, unless the file goes in parts. A ticket whose file goes in parts SHALL have no `page` step, because the page sends a file in one request. The page SHALL tell the person to cover any card number, security code or password before sending. A Cloud cell SHALL NOT offer the page step.

#### Scenario: A client with no shell keeps the file

- **WHEN** an agent with no shell receives a destination ticket and gives the person the page link
- **THEN** the person picks the file on the page, and the page shows the stored path and hash

#### Scenario: A file that goes in parts has no page

- **WHEN** an app asks for a destination ticket for a file that the server takes in parts
- **THEN** the reply holds no `page`, and its step names the file handle and the text in the call instead

## MODIFIED Requirements

### Requirement: A person can send one file from a page

The reply to an upload of one file that is saved as it arrives SHALL include a `page` link: for `save_source` and `save_evidence` with `upload`, and for an Evidence upload with a destination, also in a batch. The link SHALL open `/upload/send`, on the origin of the upload's endpoint, with a page token in the URL fragment. The page SHALL tell the person to cover any card number, security code or password before sending.

#### Scenario: A client with no shell keeps the file

- **WHEN** an agent calls `save_source` with `upload` and no `path`, and gives the person the page link
- **THEN** the person picks the file on the page, and the page shows "Saved. You can close this page."
- **AND** the Source has the title, the kind and the reason of the agent's call

### Requirement: The send page holds no secret

`/upload/send` SHALL return the same static bytes for every link and SHALL contain no token. It SHALL be served with a content security policy that allows only its own script and same-origin connections, with `Referrer-Policy: no-referrer` and `Cache-Control: no-store`. The token SHALL travel only in the fragment and in the authorization header of the send and of the status read, and the page SHALL store it only in the tab's session storage.

#### Scenario: The ticket stays out of the page and its requests

- **WHEN** a person opens the page link
- **THEN** the served page holds no token, and no request's address holds it

## ADDED Requirements

### Requirement: A Cloud cell gives the link that its gateway serves

A Cloud cell SHALL give the `page` link only when its gateway sends a pass with the request, and SHALL copy the pass into the link unchanged. A pass SHALL last at least 125 minutes, and only the cell SHALL judge when the link stops taking a file. The pass SHALL be encrypted, so that its holder reads no id of an account, a cell or a login in it. The gateway SHALL remove the header of the pass from what a client sends.

#### Scenario: The gateway does not serve the page yet

- **WHEN** an app opens an upload on a Cloud cell whose gateway sends no pass
- **THEN** the reply holds no `page`, and its step gives the person's Home link

### Requirement: The gateway denies no file that it relayed

After a byte of a send was relayed, the gateway SHALL answer with the cell's answer, also when the login ended meanwhile, and with `unknown` when it has no readable answer. It SHALL NOT answer `ended`, `busy` or `not_saved` by itself then.

#### Scenario: The login ends while the file is sent

- **WHEN** the cell saves the file and the login ended during the send
- **THEN** the page says that the file is saved

### Requirement: A file in parts has no link

An upload whose file goes in parts SHALL have no link, and its reply SHALL say that the file is too large for one.

#### Scenario: A file that goes in parts has no page

- **WHEN** an app asks for a ticket for a file that the server takes in parts
- **THEN** the reply holds no `page`, and a step says that the file is too large for a link and names what takes it

### Requirement: A save opens an upload for a file without a path

`upload` on `save_source` and `save_evidence` SHALL be valid without `path`, for a file that only the person can reach. Its reply SHALL hold the link and the status read, and no send step. Where no link can be given, the call SHALL open no upload and SHALL name the person's Home page instead.

#### Scenario: The photo is on the person's phone

- **WHEN** an agent calls `save_evidence` with an empty `upload`
- **THEN** the reply holds the page link and no step that sends from a path

### Requirement: The link goes to the person in the same answer

For an app that cannot send the file, the reply SHALL hold the `page` link, or its step SHALL name the one call that returns the link for the same lane. The step SHALL tell the agent to give the link to the person in the same answer. On Evermatter Cloud, a step that gives a link SHALL name the person's Home page for a file that is too large for the link, and SHALL give no size limit for Home.

#### Scenario: An app without a connection opens a Source upload

- **WHEN** an agent calls `save_source` with a `path` in `upload`, and its app has no connection to send the file
- **THEN** the reply holds the `page` link of that Source, and the step after the send step tells the agent to give it to the person in this answer

#### Scenario: The reply has no link

- **WHEN** an app that cannot send asks `upload_files` for a ticket of the lane `source` on a personal server
- **THEN** the step names `save_source` with an empty `upload`, and tells the agent to give the person the link of that reply in the same answer

#### Scenario: The page finds the file too large

- **WHEN** the person's file is larger than the link takes, on Evermatter Cloud
- **THEN** the reply's step already names their Home page for it, without a number

### Requirement: An open link blocks no upload

A link whose ticket has ended and that received nothing SHALL be counted apart from open tickets. At the limit for one login, the next such link SHALL end the oldest.

#### Scenario: Nobody opened the earlier links

- **WHEN** a login holds the most open links it may hold, and opens another upload
- **THEN** the upload gets its link, and the oldest unused link answers `ended`

### Requirement: An answer to a page token shows nothing of the memory

A page token SHALL open the same upload as the ticket in the reply, and a claim with either SHALL spend the one upload. An answer to a page token SHALL hold only `state`, `text`, `again` and, for a file that is too large, `max_bytes`. It SHALL name no title, path, digest, reference or access rule, and SHALL NOT tell a new file from an earlier copy. The server SHALL store only a digest of the token.

#### Scenario: The file was in the memory before

- **WHEN** a person sends a file whose bytes the memory already stores
- **THEN** the page's answer equals the answer for a new file
- **AND** the agent's status read says that the file was already kept

#### Scenario: The link and the ticket are used together

- **WHEN** one send uses the page token and another uses the ticket of the same reply
- **THEN** one file is kept at most

### Requirement: The server writes the words of the page

The server SHALL give the text for each state of an upload, and the personal page and the Cloud page SHALL show that text unchanged. The states SHALL be `ready`, `arriving`, `saving`, `saved`, `not_saved`, `held`, `unknown`, `used`, `ended`, `too_large` and `busy`. A text SHALL say "saved" only when the save committed. One contract file SHALL hold the tables and every sentence of a page, and both the server and the gateway SHALL be tested against it.

#### Scenario: The save is refused

- **WHEN** the server refuses the file and kept nothing
- **THEN** the text says that the file is not saved and why, and `again` is true while the link takes another send

#### Scenario: The phone loses its network during the send

- **WHEN** the connection breaks before the last byte
- **THEN** no text says that the file arrived or that it is too large, and the link still takes the file

#### Scenario: The save did not finish

- **WHEN** the file arrived and its save waits, is held or was kept for a later try
- **THEN** the text says that the file arrived, is not saved yet, and that the person tells the assistant

### Requirement: A refusal on the page tells nothing of the memory

The reason in a page's text SHALL come from a closed list, and SHALL name no tool, count, title or stored page.

#### Scenario: The server refuses for a reason of its own

- **WHEN** a save is refused because of a rule about the memory
- **THEN** the text says "Evermatter did not take this file" and names no rule

### Requirement: The page reads what became of its file

`GET /upload/send/status` with the page token SHALL answer with the same table, without changing the upload, until an hour after the link's end. A read that cannot be answered now SHALL say `unknown`, never that the file is not saved. An unknown, a malformed and an ended token SHALL get one answer. After an answer that was lost, the page SHALL read the status again for a bounded time, and SHALL then say that it is not known yet.

#### Scenario: The answer of the send is lost

- **WHEN** the connection breaks after the server received the file, and the save commits
- **THEN** the page shows "Saved. You can close this page." after a status read

### Requirement: A page link takes the file that the person picks

A send with a page token SHALL keep the picked file's own name and real type, whatever name and size the agent declared. Title, kind, reason, lane and destination SHALL come from the ticket. When the ticket holds a digest and the file differs, the server SHALL keep nothing and the link SHALL stay usable. A link SHALL keep at most one file, SHALL take up to five sends that keep nothing, and SHALL end after 60 minutes or with the login, whichever is first.

#### Scenario: The phone sends another format

- **WHEN** the agent declared `receipt.pdf` and the person picks `IMG_1.heic`
- **THEN** the original is stored as `IMG_1.heic` under the agent's title

#### Scenario: A second file with the same link

- **WHEN** a person sends another file after the first one was kept
- **THEN** nothing is stored and the page says that the link has been used

### Requirement: The page survives a reload

The page SHALL remove the token from the address and SHALL keep it in the tab's session storage until the upload is saved, used or ended. A new token in the address SHALL replace the stored one. The page SHALL offer to copy the link, for a browser that opens no file list.

#### Scenario: The phone unloads the page while the camera is open

- **WHEN** the browser loads the page again in the same tab before the send
- **THEN** the link still takes the file

### Requirement: Each ticket names its status read

Every upload reply that holds a status name SHALL have a `status` step that names the read, also on Cloud and for a file in parts.

#### Scenario: A large Evidence file on Cloud

- **WHEN** an app asks a Cloud cell for an Evidence ticket with a destination, for a file that goes in parts
- **THEN** the reply has a `status` step, and that read answers for this upload

### Requirement: A refused send stays refused

Each text that names a way on SHALL say that a send which the client or the person refused is not such a case: the agent SHALL NOT send the same file another way by itself, and says at most how the person can add it. The step SHALL name a file that the app holds, such as an attachment of this chat, before the link.

#### Scenario: The person declines the upload

- **WHEN** the client asks the person before the send and the person declines
- **THEN** the reply's texts tell the agent to start no other send of that file by itself

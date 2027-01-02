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

### Requirement: No other window holds the send page

The personal page and the gateway's page SHALL be served with `Cross-Origin-Opener-Policy: same-origin`.

#### Scenario: Another site opens the page

- **WHEN** a page of another origin opens the link in a new window
- **THEN** that page holds no reference to the window of the send page

### Requirement: A Cloud cell gives the link that its gateway serves

A Cloud cell SHALL give the `page` link only when its gateway sends a pass with the request, and SHALL copy the pass into the link unchanged. A pass SHALL last at least 140 minutes, and only the cell SHALL judge when the link stops taking a file. The pass SHALL be encrypted, so that its holder reads no id of an account, a cell or a login in it. The gateway SHALL remove the header of the pass from what a client sends.

#### Scenario: The gateway does not serve the page yet

- **WHEN** an app opens an upload on a Cloud cell whose gateway sends no pass
- **THEN** the reply holds no `page`, and its step gives the person's Home link

### Requirement: The Cloud edge lets the page through

The chart SHALL route `GET /upload/send` and `GET /upload/send/status` on the gateway host to the gateway, beside `POST /upload`. The routes SHALL be live before a gateway sends its first pass.

#### Scenario: A person opens a Cloud link

- **WHEN** the chart is rendered with the cloud gateway
- **THEN** both paths reach the gateway for `GET`, with the same trusted-ingress step as the upload route, and no other method does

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

`upload` on `save_source` and `save_evidence` SHALL be valid without `path`, for a file that only the person can reach. Its reply SHALL hold the link and the status read, and no send step. Where no link can be given, because the gateway sends no pass or has no upload route for the cell, the call SHALL open no upload and SHALL name the person's Home page instead.

#### Scenario: The photo is on the person's phone

- **WHEN** an agent calls `save_evidence` with an empty `upload`
- **THEN** the reply holds the page link and no step that sends from a path

#### Scenario: The cell has no upload route

- **WHEN** an agent calls `save_source` with an empty `upload` on a Cloud cell whose gateway names no upload route
- **THEN** the answer says that the file is not kept and gives the person's Home page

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

### Requirement: An unused upload can be ended

`cancel_uploads` SHALL take the status name of an upload that received no whole file, and SHALL end its link and its ticket together. It SHALL end an upload in parts that still waits for bytes, and free its place. Its answer SHALL say plainly that the upload was ended before a file arrived. Only the login that opened the upload SHALL be able to end it. While bytes are arriving, the call SHALL end nothing and SHALL say so. It SHALL NOT call a saved file ended.

#### Scenario: The link went to the wrong chat

- **WHEN** an agent passes the status name of an upload whose link nobody used to `cancel_uploads`
- **THEN** the page answers `ended`, the ticket sends nothing, and the status read says that the upload was ended before a file arrived

#### Scenario: The file is on its way

- **WHEN** the same call comes while a file is arriving by the link
- **THEN** the send goes on, and the refusal tells the agent to read the status shortly

#### Scenario: An upload in parts was given up

- **WHEN** the login that opened an upload in parts passes its status name after the sender stopped between two parts
- **THEN** the upload ends, its bytes are deleted, its place is free, and the status read says that it was cancelled
- **AND** the same call of another login ends nothing and reads as an unknown upload

#### Scenario: Every byte of the upload has come

- **WHEN** the same call comes while the file of an upload in parts is being saved
- **THEN** the save goes on, and the refusal tells the agent to read the status shortly

### Requirement: An answer to a page token shows nothing of the memory

A page token SHALL open the same upload as the ticket in the reply, and a claim with either SHALL spend the one upload. An answer to a page token SHALL hold only `state`, `text`, `again` and, while the link takes a file, `max_bytes`, the most that it takes. It SHALL name no title, path, digest, reference or access rule, and SHALL NOT tell a new file from an earlier copy. The server SHALL store only a digest of the token.

#### Scenario: The file was in the memory before

- **WHEN** a person sends a file whose bytes the memory already stores
- **THEN** the page's answer equals the answer for a new file
- **AND** the agent's status read says that the file was already kept

#### Scenario: The link and the ticket are used together

- **WHEN** one send uses the page token and another uses the ticket of the same reply
- **THEN** one file is kept at most

### Requirement: The server writes the words of the page

The server SHALL give the text for each state of an upload, and the personal page and the Cloud page SHALL show that text unchanged. The states SHALL be `ready`, `arriving`, `saving`, `saved`, `not_saved`, `held`, `unknown`, `used`, `ended`, `too_large` and `busy`. A text SHALL say "saved" only when the save committed. One contract file SHALL hold the tables, the way a limit is written and every sentence of a page, and both the server and the gateway SHALL be tested against it.

#### Scenario: The save is refused

- **WHEN** the server refuses the file and kept nothing
- **THEN** the text says that the file is not saved and why, and `again` is true while the link takes another send

#### Scenario: The phone loses its network during the send

- **WHEN** the connection breaks before the last byte
- **THEN** no text says that the file arrived or that it is too large, and the link still takes the file
- **AND** the send answers 400, never 408, after which a browser may send again by itself

#### Scenario: The save did not finish

- **WHEN** the file arrived and its save waits, is held or was kept for a later try
- **THEN** the text says that the file arrived, is not saved yet, and that the person tells the assistant

### Requirement: A page's send has an end

A send with a page token SHALL end when it brings no byte for 60 seconds, and when it has run for 60 minutes from its claim, also while bytes still come. Such an end SHALL keep nothing, SHALL answer as a broken connection does, and SHALL leave the link usable.

#### Scenario: A sender that trickles

- **WHEN** a send brings one byte in each half minute and has run for 60 minutes
- **THEN** the server ends it and keeps nothing, and the link takes another send

### Requirement: A refusal on the page tells nothing of the memory

The reason in a page's text SHALL come from a closed list, and SHALL name no tool, count, title or stored page.

#### Scenario: The server refuses for a reason of its own

- **WHEN** a save is refused because of a rule about the memory
- **THEN** the text says "Evermatter did not take this file" and names no rule

### Requirement: The page reads what became of its file

`GET /upload/send/status` with the page token SHALL answer with the same table, without changing the upload, until 75 minutes after the link's end. A read that cannot be answered now SHALL say `unknown`, never that the file is not saved. An unknown, a malformed and an ended token SHALL get one answer. After an answer that was lost, the page SHALL read the status again for a bounded time, and SHALL then say that it is not known yet.

#### Scenario: The send began in the last minute of the link

- **WHEN** a send that began in the link's last minute runs for one hour, and its answer is lost
- **THEN** the page can still read its result for 15 minutes

#### Scenario: The answer of the send is lost

- **WHEN** the connection breaks after the server received the file, and the save commits
- **THEN** the page shows "Saved. You can close this page." after a status read

### Requirement: The page waits for a server before a send

An `unknown` that found nothing out SHALL come with status 503. Before this tab has sent a file, a read without an answer SHALL make the page say that Evermatter cannot be reached now, and the page SHALL read again once a minute without an end. It SHALL show the form when a read says `ready`.

#### Scenario: The server is away when the person opens the link

- **WHEN** no read gets an answer for several minutes, no file was sent, and the server then comes back
- **THEN** the page never says that a save is not known, and it shows the form at the first read that says `ready`

### Requirement: A page link takes the file that the person picks

A send with a page token SHALL keep the picked file's own name and real type, whatever name and size the agent declared. Title, kind, reason, lane and destination SHALL come from the ticket. When the ticket holds a digest and the file differs, the server SHALL keep nothing and the link SHALL stay usable. A link SHALL keep at most one file, SHALL take up to five sends that keep nothing, and SHALL end after 60 minutes or with the login, whichever is first.

#### Scenario: The phone sends another format

- **WHEN** the agent declared `receipt.pdf` and the person picks `IMG_1.heic`
- **THEN** the original is stored as `IMG_1.heic` under the agent's title

#### Scenario: A second file with the same link

- **WHEN** a person sends another file after the first one was kept
- **THEN** nothing is stored and the page says that the link has been used

### Requirement: A picked file's name is safe to store and to show

A send with a page token SHALL drop characters that do not print from the file's name. A name that is too long for the disk SHALL be cut, with its extension kept, and the outcome SHALL say that the name was shortened. When the agent gave no title, the outcome of the status read SHALL NOT repeat the name. No step that the server writes for a file that came by a link SHALL repeat it either. The receipt alone SHALL hold it.

#### Scenario: The name hides its type

- **WHEN** the picked file's name holds a character that turns the writing direction
- **THEN** the stored name has no such character, and it ends with the file's real extension

#### Scenario: The name is too long for the disk

- **WHEN** a person picks a file whose name is longer than a file name may be
- **THEN** the file is kept under a shorter name with the same extension
- **AND** the outcome of the status read says that the name was shortened

#### Scenario: The agent gave no title

- **WHEN** a file came by the link for a save without a title
- **THEN** the outcome of the status read says that the file is kept and came by the link, and does not repeat its name

### Requirement: Another link starts the page again

Another token in the page's address SHALL replace the stored one. The page SHALL then forget the chosen file and read the state of the new link. This SHALL hold for the personal page and for the gateway's page.

#### Scenario: A second link opens in the same tab

- **WHEN** the person picked a file for one link, and the address of the tab then gets another link
- **THEN** the page shows no chosen file and reads the state of the new link, and a send needs a new pick

### Requirement: The page survives a reload

The page SHALL remove the token from the address, and SHALL keep it in the tab's session storage only while the link takes a file or its answer may still change. It SHALL remove the token there at every end that takes no other send, also a refusal. This SHALL hold for the personal page and for the gateway's page. The page SHALL offer to copy the link, for a browser that opens no file list.

#### Scenario: The phone unloads the page while the camera is open

- **WHEN** the browser loads the page again in the same tab before the send
- **THEN** the link still takes the file

### Requirement: The page says whose memory gets the file

Before a send the page SHALL say whose memory gets the file: the person's own when their assistant made the link, and otherwise that of the person who sent them the link, whom they have to trust. This SHALL hold for the personal page and for the gateway's page.

#### Scenario: A stranger passes on a link of their own

- **WHEN** a person opens a link that somebody else's assistant made
- **THEN** the page says whose memory gets the file before the person can send one

### Requirement: The listed edition gives the person a link

The plugin edition that ships text alone SHALL tell the agent to keep a file without a handle through `save_source` or `save_evidence` with an empty `upload`, and to give the person the reply's `page` link in the same answer. Where the reply has no link, it SHALL give the person's Home page. It SHALL tell the agent never to pass a path in `upload` and never to call `upload_files`. No edition's skill SHALL say that a send without a destination is saved as it arrives.

#### Scenario: A photo on the person's phone

- **WHEN** an agent with this edition reads how to keep a file that has no handle
- **THEN** the first way is the link, the second is the Home page, and no way needs a script or a command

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

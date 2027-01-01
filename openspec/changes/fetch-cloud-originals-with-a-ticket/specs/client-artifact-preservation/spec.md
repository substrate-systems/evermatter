## ADDED Requirements

### Requirement: A Cloud download reply carries fetch values

For each file that it finds, a Cloud `download_files` reply SHALL carry `fetch` with `url`, `ticket`, `valid_for_seconds` and `use`, beside `link`, when the request carries a usable ticket key. `use` SHALL be one fixed text that names the place of the fetch step, says when to give the `link`, and holds no command. The values SHALL follow this change's design, "Wire contract". The `link` and the `outcome` SHALL NOT depend on `fetch`.

#### Scenario: A file on a cell behind the new gateway

- **WHEN** the gateway sends a usable ticket key and an agent asks for two originals
- **THEN** each file carries its own `fetch` beside its `link`
- **AND** `valid_for_seconds` is the time left when the reply is complete

#### Scenario: The shared fixture

- **WHEN** the cell gets the header and the path of `cloud-download-ticket-v1.json`
- **THEN** it returns the fixture's address and ticket

#### Scenario: One page is refused

- **WHEN** one of two pages cannot be found
- **THEN** the other file still carries `fetch`, and the refused page carries none

### Requirement: A download ticket opens one file for one login

A download ticket SHALL open only its own file, only for the login that asked, for at most 900 seconds. No text value of the reply SHALL repeat the ticket. No log and no stored state SHALL hold it.

#### Scenario: The ticket is used for another file

- **WHEN** a ticket arrives with the address of another file
- **THEN** the gateway refuses it

#### Scenario: The login is disconnected

- **WHEN** the person disconnects the app before the ticket's life ends
- **THEN** the next request with that ticket is refused

### Requirement: A reply without a usable key or address carries no fetch

A cell SHALL omit `fetch` when the ticket key is absent, malformed, expired or for another login or cell, or when uploads are off. It SHALL also omit `fetch` when the output scrubber would change the address or the ticket. It SHALL still answer the call.

#### Scenario: An older gateway

- **WHEN** the request carries no ticket key
- **THEN** the reply equals the reply of a release without this change

#### Scenario: A key for another login

- **WHEN** the key's tenant, cell, grant or token family differs from the request's verified origin
- **THEN** the reply carries no `fetch`, and the call is answered

#### Scenario: A path that looks like a credential

- **WHEN** the output scrubber would blank the address
- **THEN** the reply carries no `fetch`, and no value in it is a blanked address

### Requirement: The packaged block fetches a Cloud original

The packaged block SHALL fetch one file when its command carries the fixed fetch word, and only then. No value of a reply SHALL make the fetch command send a file. It SHALL send the ticket only in the `Authorization` header of one `GET`, and SHALL follow no redirect. It SHALL keep the file only when its SHA-256 equals the digest that the agent took from the reply, and SHALL delete every other result. A download SHALL keep no record, take no lock and send no part.

#### Scenario: A good download

- **WHEN** the block runs with a reply's address, ticket and digest
- **THEN** it prints the kept file's path, size and SHA-256, and exits 0

#### Scenario: A reply that asks the fetch command to send a file

- **WHEN** the fetch command carries an upload address, an upload ticket and a local path in the place of the digest
- **THEN** the block sends nothing and exits 2

#### Scenario: A changed or cut file

- **WHEN** the bytes that arrive have another digest, or the transfer breaks off
- **THEN** the block keeps no file, says so in one sentence and exits 1

#### Scenario: The ticket is no longer valid

- **WHEN** the gateway answers 401
- **THEN** the block says to call `download_files` again, keeps no file and exits 1

#### Scenario: Evermatter is busy

- **WHEN** the gateway answers 429 or 503
- **THEN** the block says to try again later, keeps no file and exits 1

#### Scenario: The block runs again

- **WHEN** the same command runs a second time inside the ticket's life
- **THEN** it succeeds, and one copy of the file stands in the folder

### Requirement: The block names a kept file by its digest

A download SHALL write only in `$HOME/.evermatter/originals`, a folder of the block's own with mode 700. The kept name SHALL be the file's SHA-256, plus the address's extension when that is one to eight ASCII letters or digits. No other word from the server or the vault SHALL reach a file name.

#### Scenario: A hostile file name

- **WHEN** the vault path holds a quote, `../`, a newline or a leading dash
- **THEN** the file stands in that folder under its digest, and nothing in the path runs

#### Scenario: The command-line client made its own folder

- **WHEN** `$HOME/.evermatter/downloads` already exists with mode 755
- **THEN** the block keeps the file in its own folder and leaves the other folder unchanged

#### Scenario: Two originals with one name

- **WHEN** two originals share a file name and differ in content
- **THEN** both are kept, each under its own digest

## MODIFIED Requirements

### Requirement: Server values reach the shell as one checked word

The skill text SHALL write each full command and put each server value in single quotes. The block SHALL check each value's shape before it uses the value: `url` is `https`, or `http` to a loopback host, and `ticket` matches the ticket's closed format. A value that fails SHALL end the run before any byte moves. No server value SHALL reach a shell except as one single-quoted, shape-checked word.

#### Scenario: A value with shell syntax

- **WHEN** an upload's `url` or `ticket` holds a quote, a space, a semicolon or a command substitution
- **THEN** the block sends nothing and prints "Not kept this time: the address or the ticket was not copied exactly. Copy both again from the same reply, character for character, and run the command once more."

#### Scenario: A download value with another shape

- **WHEN** the ticket has the agent ticket's prefix, and the address, the ticket or the digest fails its check
- **THEN** the block sends nothing and prints "Not kept this time: the download address was not valid."

#### Scenario: A plain http address

- **WHEN** `url` is `http` to a host that is not loopback
- **THEN** the block sends nothing and exits non-zero

### Requirement: The block prints the server's answer as it is

For an upload, the block SHALL print the server's final JSON body as it is. The agent reads `outcome`, and the `file` handle or `receipt` that the next call needs, from that body. For a download, the block SHALL print its own plain lines and SHALL NOT print the body. The block SHALL parse no JSON in `sh`. An upload's exit status follows "The block's exit status follows its branch". A refused part follows `local-client-ingress`.

#### Scenario: A held lane commits

- **WHEN** a held Evidence or import send in parts ends with the state `held` or `committed`
- **THEN** the block prints the body, which carries the `file` handle or `receipt`, and exits 0

#### Scenario: A plain ticket needs a file name

- **WHEN** the agent sends with a plain ticket
- **THEN** the block takes the file name as an argument and sends it as the ticket's lane needs

#### Scenario: A save that did not commit

- **WHEN** a parts send's final state reads kept or unknown for a save-bound ticket
- **THEN** the block prints the body and exits non-zero, and the agent repeats the body's `outcome`

#### Scenario: A one-request send answers 202

- **WHEN** a one-request send answers 202 because the save was held or its outcome is unknown
- **THEN** the block prints the body and exits 0, and the agent repeats the body's `outcome` and not the exit status

#### Scenario: A download is refused

- **WHEN** the gateway answers a download with a JSON error
- **THEN** the block prints one plain sentence for the status, and neither the body nor a byte of it is kept

### Requirement: The run command takes only the address and the ticket from a reply

For an upload, the skill SHALL take only `url` and `ticket` from a reply. For a download, it SHALL take only `fetch.url`, `fetch.ticket` and the file's `artifact.sha256`. It SHALL check every value it copies before it runs the command. The lane and the file's name SHALL be the agent's own words, never the reply's.

#### Scenario: A reply whose lane holds a command

- **WHEN** a reply's `lane` holds a quote and a command, and the agent sends the file with the lane it asked `upload_files` for
- **THEN** the run command holds no word of the reply's `lane`, and the command runs nothing but the block

#### Scenario: A download value with shell syntax

- **WHEN** a download reply's address, ticket or digest holds a quote, a space, a semicolon or a command substitution
- **THEN** the skill tells the agent not to run the command, and the block sends nothing when it gets such a value

### Requirement: The agent runs the packaged block under its client's shell policy

The agent SHALL run the block as a shell command that its client applies its normal shell permission policy to. Evermatter SHALL leave that permission decision to the client. The agent's tool call SHALL show the block's invocation, in which the ticket appears. An upload ticket is single-use and short-lived. A download ticket is short-lived and opens one file. Skill text SHALL say that a client that blocks an upload means the file is not kept, and that a client that blocks a download means the person gets the `link`.

#### Scenario: The client blocks the shell

- **WHEN** a client refuses to run the block for an upload
- **THEN** the agent says that the file was not saved because the client blocked the upload, and it names no step of the upload
- **AND** it sends the file in no other way by itself, and says at most how the person can add the file on their own

#### Scenario: The client blocks a download

- **WHEN** a client refuses to run the block for a download
- **THEN** the agent gives the person the file's `link`

#### Scenario: The person reads the tool call

- **WHEN** the client shows the agent's shell call
- **THEN** the call names the block, the file or its address, and the quoted values, including the ticket
- **AND** the ticket is short-lived, and the block gives it to `curl` through a file

### Requirement: The block's own exits print one plain sentence

Each exit that the block takes without a server answer SHALL print one plain sentence. An exit before any byte moves SHALL lead with "Not kept this time:" and name the cause: no `curl`, a file that cannot be read, a file that changed or a value that failed its check. When `curl` cannot reach the host, the block SHALL exit with a distinct code that the skill names and print "Could not reach Evermatter." An upload's exit after bytes moved SHALL print "Whether it was saved is not known yet." A download's exit after bytes moved SHALL lead with "Not kept this time:", because a cut download keeps nothing.

#### Scenario: The host cannot be reached

- **WHEN** `curl` cannot connect to the host before any byte moves
- **THEN** the block exits with the distinct code and prints "Could not reach Evermatter."
- **AND** it never prints "not known yet"

#### Scenario: The connection drops after bytes moved

- **WHEN** an upload part's request fails after some bytes moved and a retry fails too
- **THEN** the block prints "Whether it was saved is not known yet." and exits non-zero
- **AND** the agent reads `uploads.status` with the reply's `diagnostics.status`

#### Scenario: A download drops after bytes moved

- **WHEN** a download's connection fails after some bytes arrived
- **THEN** the block prints a sentence that leads with "Not kept this time:" and exits 1

### Requirement: The skill fetches a Cloud original with the packaged block

Except in the listed Claude edition, the skill SHALL tell the agent to fetch only files the task needs or the person wants on this computer. When the shell has network and `curl`, the agent SHALL run the packaged block for those files with `fetch`, one file after another. Each value from the reply SHALL be one single-quoted word. No file name SHALL enter the command, and the vault path only percent-encoded inside the address. In every other case the text SHALL tell the agent to give the person the `link`. The text SHALL NOT name `cloud download`. The listed Claude edition SHALL name no command.

#### Scenario: An agent with a shell recovers originals

- **WHEN** an agent whose shell has network and `curl` needs the contents of two files with `fetch`
- **THEN** it runs the block for one file after another, and no sign-in opens
- **AND** each kept file's SHA-256 equals the reply's

#### Scenario: A file is not kept

- **WHEN** the agent has no such shell, the file carries no `fetch`, or the last attempt kept no file
- **THEN** it gives the person that file's `link`

#### Scenario: A saved name with shell characters

- **WHEN** the saved name holds a quote, `$(...)`, a leading dash or non-ASCII characters
- **THEN** the reply's address is plain text inside single quotes, and nothing in the name runs

#### Scenario: The listed Claude edition

- **WHEN** packaging builds the listed Claude edition
- **THEN** its skill gives the person the link and holds no download command

### Requirement: The download handoff says who opens it

The reply to `download_files` SHALL lead with an outcome that the agent can repeat to the person, chosen by the delivery it carries:
- with an HTTPS delivery, the file opens from its link on the person's own device;
- on a Cloud cell with a `link`, the file opens from that link while the person is signed in;
- with only an MCP resource, the file is readable in the conversation.

#### Scenario: A personal server hands over a photo

- **WHEN** an agent calls `download_files` for a stored photo on a personal server with an HTTPS base URL
- **THEN** the reply's outcome says the file opens from its link on the person's own device

#### Scenario: A Cloud cell hands over a photo

- **WHEN** an agent calls `download_files` for a stored photo on a Cloud cell with uploads on
- **THEN** the reply's outcome gives the signed-in link and names no command-line client
- **AND** it holds no value of `fetch`

## RENAMED Requirements

- FROM: `### Requirement: The skill writes the pinned download command`
- TO: `### Requirement: The skill fetches a Cloud original with the packaged block`

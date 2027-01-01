## ADDED Requirements

### Requirement: A local owner can save a file by its path without a sign-in

A save with `upload` SHALL issue the upload where the call is a proven stdio request, or carries the service key to a loopback HTTP server without a sign-in. The proof SHALL be taken when the upload is issued, and never from the request that sends the bytes. The caller's audience SHALL stay what it was. Every other caller without a verified login SHALL get the refusal that names the inline argument.

#### Scenario: A picture on a local HTTP server

- **GIVEN** a loopback HTTP server without a sign-in
- **WHEN** the assistant calls `save_evidence` with the path of a picture and runs the send step
- **THEN** the picture is stored with its exact bytes under the given scope and category

#### Scenario: The file arrived and the server restarts

- **GIVEN** a local HTTP server that holds an arrived file, because its store was busy
- **WHEN** the server restarts
- **THEN** it saves the file, and the status of the upload names the saved page

#### Scenario: The service key was changed

- **WHEN** a ticket is sent after the server got another service key
- **THEN** it is refused and no byte is kept

#### Scenario: A REST call

- **WHEN** a REST call with the service key asks for an upload
- **THEN** it gets the refusal that names the inline argument

### Requirement: A stdio server takes bytes at a loopback address while an upload is open

While an upload of a stdio server is open, the server SHALL listen on `127.0.0.1` at a port that the system picks, and the upload SHALL name that address. An upload is open until its send has its answer and its session for parts has settled, or until it has ended unused. Without an open upload, a stdio server SHALL listen on no port.

#### Scenario: A PDF over stdio

- **WHEN** the assistant calls `save_source` with the path of a PDF and runs the send step
- **THEN** one Source holds the PDF's exact bytes
- **AND** the reply of the send names the saved page

#### Scenario: A file in parts

- **WHEN** the file is larger than one request and its ticket is used for a session
- **THEN** the port stays open until the last part is in and the session has its result

#### Scenario: The last upload ends

- **WHEN** the last open upload is answered or has ended
- **THEN** the port is closed

#### Scenario: The listener cannot start

- **WHEN** no port can be opened
- **THEN** the save is refused with the reason and no upload is issued

### Requirement: A stdio send is saved or refused

A stdio server SHALL answer a send only when the file is saved or refused, and SHALL NOT promise to save it later. When it cannot save, it SHALL delete the bytes, say that the file is not saved, and leave the ticket usable until its time ends. A server whose process cannot commit to the vault SHALL refuse the save before it issues a ticket.

#### Scenario: The store stays busy

- **WHEN** a file arrives over stdio and the store does not become free in time
- **THEN** the answer says that the file is not saved and to send it again, and no copy stays on disk

#### Scenario: Another server holds the vault

- **GIVEN** a stdio server on a vault whose store another process runs
- **WHEN** the assistant calls a save with `upload`
- **THEN** it is refused, and no ticket is issued

### Requirement: The loopback listener answers only its own senders

The listener SHALL refuse a request whose `Host` is not its own address and port, and one whose `Origin` is present and not its own. Apart from the upload's page, it SHALL require a ticket, a session secret or a page token that this process issued. It SHALL refuse the general upload key and SHALL serve neither the tools nor the REST routes. A request to it SHALL NOT count as a stdio request.

#### Scenario: A page under another name

- **WHEN** a browser sends a request whose `Host` is a name that leads to this computer
- **THEN** it is refused before any route runs

#### Scenario: Another program knocks

- **WHEN** a program without a token sends a file
- **THEN** it is refused, no byte is kept, and nothing about the memory is told

### Requirement: A local send that cannot connect is told plainly

For a send to a loopback address that could not connect, the shipped text SHALL say that the shell may be in a sandbox. It SHALL tell the assistant to ask once for the command outside it where the client offers that, and else to say that the file is not kept. The upload SHALL still take the file until it ends.

#### Scenario: The sandbox blocks the address

- **GIVEN** a shell that cannot reach `127.0.0.1` and a client with no way to allow it
- **WHEN** the send step fails to connect
- **THEN** the assistant says that the file is not kept, and does not say to try again later

### Requirement: The person can send a local file from a page

Where the server offers the page of an upload, a local install SHALL offer it at its own address, in the reply of each save with `upload`. The shipped text SHALL give the person the link where the client has no shell or the send could not connect. A send that the person refused SHALL NOT lead to the link.

#### Scenario: A client without a shell

- **WHEN** the person opens the link and picks the file
- **THEN** the file is saved by the call that opened the upload

#### Scenario: The person refused the command

- **WHEN** the person refuses the send step
- **THEN** the assistant says that the file is not kept and offers no link by itself

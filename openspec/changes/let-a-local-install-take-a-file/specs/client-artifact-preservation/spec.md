## ADDED Requirements

### Requirement: A local owner can open an upload without a sign-in

Where a proven stdio request, or a request with the service key to a loopback HTTP server without a sign-in, calls a save with `upload`, the server SHALL issue the upload bound to the running process. A ticket, a page link and a held file of that upload SHALL work only in that process. Every other caller without a verified login SHALL get the refusal that names the inline argument.

#### Scenario: A picture on a local HTTP server

- **GIVEN** a loopback HTTP server without a sign-in
- **WHEN** the assistant calls `save_evidence` with the path of a picture and runs the send step
- **THEN** the picture is stored with its exact bytes under the given scope and category

#### Scenario: The server was restarted

- **GIVEN** an upload that the server issued before a restart
- **WHEN** the ticket is sent to the new process
- **THEN** it is refused as ended and no byte is kept

#### Scenario: A REST call

- **WHEN** a REST call with the service key asks for an upload
- **THEN** it gets the refusal that names the inline argument

### Requirement: A stdio server takes bytes at a loopback address while an upload is open

While an upload of a stdio server is open, the server SHALL listen on `127.0.0.1` at a port that the system picks, and the upload SHALL name that address. The listener SHALL serve only the routes of an upload and its page. It SHALL stop when no upload is open and no send runs. A stdio server without an open upload SHALL listen on no port.

#### Scenario: A PDF over stdio

- **WHEN** the assistant calls `save_source` with the path of a PDF and runs the send step
- **THEN** one Source holds the PDF's exact bytes
- **AND** the reply of the send names the saved page

#### Scenario: The person sends the file

- **GIVEN** a client without a shell
- **WHEN** the person opens the upload's page and picks a file
- **THEN** the file is saved by the call that opened the upload

#### Scenario: The last upload ends

- **WHEN** the last open upload is used or has ended
- **THEN** the port is closed

#### Scenario: The listener cannot start

- **WHEN** no port can be opened
- **THEN** the save is refused with the reason and no upload is issued

### Requirement: The loopback listener answers only its own senders

The listener SHALL refuse a request whose `Host` is not its own address and port, and one whose `Origin` is present and not its own. Apart from the page, it SHALL require a ticket or a page token of this process. It SHALL refuse the general upload key and SHALL NOT serve the tools or the REST routes.

#### Scenario: A page under another name

- **WHEN** a browser sends a request whose `Host` is a name that leads to this computer
- **THEN** it is refused before any route runs

#### Scenario: Another program knocks

- **WHEN** a program without a token sends a file
- **THEN** it is refused and no byte is kept

### Requirement: A send that cannot connect leaves the person a way

The reply of an upload on a local install SHALL hold the send step and the page link. It SHALL say that the link is the way on when the send could not connect, and that the file is not kept when the link does not open either. A send that the person or the client refused SHALL NOT lead to an offer of the link.

#### Scenario: The client's sandbox blocks the address

- **GIVEN** a shell that cannot reach `127.0.0.1`
- **WHEN** the send step fails to connect
- **THEN** the assistant gives the person the link
- **AND** the upload still takes the file

## MODIFIED Requirements

### Requirement: A complete upload waits for a temporary refusal to clear

For a one-request Source or Evidence ticket that a verified login asked for and that carries a save, the service SHALL retry eligible temporary refusals for up to 23 hours from arrival, leaving an hour before even the earliest successful claim can expire. One session SHALL keep the verified bytes, issuing authority, save arguments, arrival key and status name. The save SHALL stay out of the write queue.

#### Scenario: A complete file qualifies for a session

- **WHEN** the worker may act for the sender, the login has fewer than eight live arrivals and the disk has room above its floor
- **THEN** the service makes the part durable and publishes the session before the first save
- **AND** the first save, every retry and cancellation take the same session lock
- **AND** the service extends the ticket status, links or copies the part and flushes it before publishing one durable live record
- **AND** a stop before publication leaves the original hold and at most an orphan part that the sweep can remove or the next admission can replace
- **AND** a readable live record admits the session even if the directory sync reports an error after the rename

#### Scenario: The file arrives while the store is busy

- **WHEN** the service takes responsibility for the retry
- **THEN** HTTP 202 and the `waiting` status say in one sentence that the file arrived, it is not saved yet and the service will retry automatically until the stated deadline
- **AND** neither tells the sender to send or redeem the file
- **AND** the service keeps the verified bytes before the first save and throughout each retry, even if the temporary hold expires or cannot be restored
- **AND** neither the first refusal nor a retry creates a redeemable save or a separate pin
- **AND** if the hold quota or free space prevents a retry, the service tries again until the deadline
- **AND** the service saves it without a further request and the status reads `saved`

#### Scenario: The service restarts or the sender repeats the upload

- **WHEN** the service restarts with a save pending
- **THEN** one session resumes the save under the same authority checks as an upload in parts
- **AND** a stop while waiting for the store leaves the save free to run when the store is ready
- **AND** for files covered by duplicate lookup, sending the same file with a new ticket before or after the save creates no second Source
- **AND** protected Sources skip duplicate lookup, so a new ticket can store another copy

#### Scenario: The save outcome is uncertain

- **WHEN** a running attempt has no confirmed outcome, including after a stop or a failed outcome write
- **THEN** the service repeats only the same call under the original key, with the same handle and arguments and the same separate key for a renamed Evidence file
- **AND** the writer replays a completed result or a proven commit without a second write, even for a protected Source
- **AND** an automatic retry never replaces an unknown claim, including after a stop during the save itself
- **AND** without proof the status reads `unknown` with instructions to check again or discard the waiting copy
- **AND** the session keeps the part, its slot and reserved space until resolution, cancellation, loss of authority or the original deadline

#### Scenario: A waiting session wakes

- **WHEN** a timer or restart wakes a session
- **THEN** the live session record alone decides whether another save may run
- **AND** a failed timer read schedules another read with the usual back-off, capped at the last known deadline while it is still ahead
- **AND** a stale status or a failed status write cannot authorize an attempt
- **AND** a missing or expired ticket status cannot hide a session receipt or stop a retry
- **AND** a recovered receipt answers the send as saved, even when the first reply was uncertain
- **AND** an unreadable session asks the sender to check again before it reveals any held file
- **AND** a ticket outside this path stays readable if the session directory cannot be read

#### Scenario: A refusal needs a manual remedy

- **WHEN** a refused save needs a held file or a kept save for redemption
- **THEN** the worker durably ends retries with the intended intake reference before keeping the save
- **AND** the kept row alone owns its pin and is visible, redeemable and dismissible immediately
- **AND** after a stop a saved receipt or an applied row counts as saved, a kept row supplies the remedy, and otherwise the worker verifies the hold or rebuilds it from the part for a fresh hour
- **AND** the worker moves the record into receipts before publishing the held file, removing the part or releasing its reserved space
- **AND** after a stop beyond the move the existing sweep removes the leftover part and its reservation
- **AND** the worker checks the original deadline before rebuilding a hold and ends an unverifiable retirement as unknown at that deadline, removing its private bytes
- **AND** the private hold stays unavailable until retirement and is removed on success or cancellation

#### Scenario: The sender cancels a waiting copy

- **WHEN** the issuing login passes the status name to `cancel_uploads` while the file waits
- **THEN** the service records cancellation before removing the part and releasing its space
- **AND** cancellation cannot undo a save that already committed or deny an uncertain save
- **AND** a different login gets the same answer for a busy upload and an absent one
- **AND** a busy lock gives no acknowledgement of cancellation and no restart revives a cancelled session

#### Scenario: A retry can no longer run

- **WHEN** the personal server finds the issuing login ended, the deadline arrives or a failure ends the retries
- **THEN** the session checks the original save's replay evidence and releases its bytes
- **AND** proof of a commit or a stored result reads as saved, and only proof that nothing committed permits a failure to say the file was not saved
- **AND** if the outcome is still uncertain, including on cancellation, the status says "It may not have been saved; look for it before you send it again."
- **AND** a person sending again and uploads in parts retain their existing retry rules

#### Scenario: A Cloud cell resumes the save

- **WHEN** the cell has no login to check in the background
- **THEN** it checks the stored binding and current access as it does for an upload in parts

#### Scenario: The service cannot take over

- **WHEN** the sender lacks authority for a background save, the separate arrival limit is full, disk space runs out or admission fails before publication
- **THEN** the original one-request save runs with its ordinary hold, kept save and reply
- **AND** no session, part or automatic retry remains
- **AND** arrived files take no open upload slots, even when five files arrive together

### Requirement: The way on is the ticket's page on a personal server

On a personal server, except a local install that serves no page for the file, the step SHALL give the reply's `page` link when the reply has one, and SHALL say that the file is kept only when the `status` step reads `saved`. A reply without a page SHALL say that this app cannot send the file, and SHALL name what keeps it: a file handle, or the text in the call. It SHALL also name the call that returns a page, unless the file goes in parts and is too large for that page. For a Source upload it SHALL say that this page keeps the file as proof.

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

#### Scenario: A local install has no page

- **WHEN** an app calls `save_source` or `save_evidence` with `upload` on a local install that serves no page for the file
- **THEN** the step names no page and no call that returns one, and says that the file is not kept

## ADDED Requirements

### Requirement: A local owner can save a file by its path without a sign-in

A save with `upload` SHALL issue the upload where the call is a proven stdio request, or carries the service key to a loopback HTTP server without a sign-in. The proof SHALL be taken when the upload is issued, and never from the request that sends the bytes. The caller's audience SHALL stay what it was. Every other caller without a verified login SHALL get the refusal that names the inline argument.

#### Scenario: A picture on a local HTTP server

- **GIVEN** a loopback HTTP server without a sign-in
- **WHEN** the assistant calls `save_evidence` with the path of a picture and runs the send step
- **THEN** the picture is stored with its exact bytes under the given scope and category

#### Scenario: The store is busy on a local HTTP server

- **GIVEN** a file that arrived while the store was busy
- **WHEN** the send is answered
- **THEN** the answer says that the file is not saved yet, is held for one hour, and is saved by calling the save again with the handle it names
- **AND** that call saves it, also after a restart within the hour

#### Scenario: A file above one request

- **WHEN** the file is larger than one request
- **THEN** it is refused, the message names the limit of one request and no parts, and no session for parts is opened

#### Scenario: The service key was changed

- **WHEN** a ticket is sent after the server got another service key
- **THEN** it is refused and no byte is kept

#### Scenario: A REST call

- **WHEN** a REST call with the service key asks for an upload
- **THEN** it gets the refusal that names the inline argument

#### Scenario: A client signs in to the local HTTP server with its own token

- **GIVEN** a local HTTP server without a base URL
- **WHEN** a client with a verified local token saves a file by its path
- **THEN** it gets an upload at the server's own loopback address, bound to its login
- **AND** it keeps what its login allows, such as `upload_files` and a file in parts

### Requirement: A stdio server takes bytes at a loopback address while an upload is open

While an upload of a stdio server is open, the server SHALL listen on `127.0.0.1` at a port that the system picks, and the upload SHALL name that address. An upload is open until its send has used the ticket and has its answer, or the ticket has ended, and one whose file came from its page also until that page has read the outcome, at most ten minutes after the send. Without an open upload, a stdio server SHALL listen on no port.

#### Scenario: A PDF over stdio

- **WHEN** the assistant calls `save_source` with the path of a PDF and runs the send step
- **THEN** one Source holds the PDF's exact bytes
- **AND** the reply of the send names the saved page

#### Scenario: The last upload ends

- **WHEN** the last open upload is answered or has ended, and no page waits for its outcome
- **THEN** the port is closed

#### Scenario: The listener cannot start

- **WHEN** no port can be opened
- **THEN** the save is refused with the reason and no upload is issued

### Requirement: A stdio send keeps no file for later

A stdio server SHALL answer a send when the save has an outcome, and SHALL NOT promise to save the file later. When it is proven that nothing was written, the server SHALL delete the bytes, say that the file is not saved, and leave the ticket usable until its time or its sends end. A server whose process cannot commit to the vault SHALL refuse the save before it issues a ticket.

#### Scenario: The store stays busy

- **WHEN** a file arrives over stdio and the store does not become free in time
- **THEN** the answer says that the file is not saved and to send it again, and no copy stays on disk

#### Scenario: The copy cannot be deleted

- **WHEN** nothing was written and the copy of the file cannot be deleted then
- **THEN** the answer says that the file is not saved and that a copy is still on this computer, and never that nothing was kept
- **AND** the ticket stays used

#### Scenario: Another server holds the vault

- **GIVEN** a stdio server on a vault whose store another process runs
- **WHEN** the assistant calls a save with `upload`
- **THEN** it is refused, and no ticket is issued

### Requirement: An outcome that is not known is told as such

When a stdio server cannot prove whether a save was written, its answer SHALL say so and point to the status of the upload. The ticket SHALL stay used, and the file SHALL be held until it is saved, at most one hour.

#### Scenario: The outcome of the save is not known

- **WHEN** the save may have been written and this cannot be proven
- **THEN** the answer says that it is not known yet and names the status to read, and does not ask for a second send

#### Scenario: It turns out that nothing was written

- **WHEN** the assistant reads the status within the hour
- **THEN** the status says that the file is not saved, and the save called again with its handle stores it

### Requirement: The loopback listener answers only its own senders

The listener SHALL refuse a request whose `Host` is not its own address and port, and one whose `Origin` is present and not its own. Apart from the upload's page, it SHALL require a ticket or a page token that this process issued. No other route and no other process SHALL accept the ticket of a stdio server. The listener SHALL refuse the general upload key and SHALL serve neither the tools nor the REST routes. A request to it SHALL NOT count as a stdio request.

#### Scenario: A page under another name

- **WHEN** a browser sends a request whose `Host` is a name that leads to this computer
- **THEN** it is refused before any route runs

#### Scenario: The ticket reaches a server with a sign-in

- **GIVEN** a server with a sign-in on the same vault
- **WHEN** a ticket of a stdio server is sent to its upload route
- **THEN** it is refused, no byte is kept, and the ticket still works at the stdio server's port

#### Scenario: Another program knocks

- **WHEN** a program without a token sends a file
- **THEN** it is refused, no byte is kept, and nothing about the memory is told

### Requirement: A file is called kept only when it is the sender's own

The shipped text, and the `if_transfer_fails` of an upload that has a status, SHALL tell the assistant to compare the hash in the status of the upload with its file's before it says that the file is kept because that status says so. When they differ, the text SHALL say that the file is not kept and to call the save again. This SHALL hold for every upload address.

#### Scenario: Another program used the ticket first

- **GIVEN** a ticket over stdio that another program used for its own file, after which the port was closed
- **WHEN** the assistant's own send cannot connect and it reads a status that says `saved`
- **THEN** the status gives the hash of the file that was stored
- **AND** the text tells the assistant to compare it and, as it differs, to say that its file is not kept

### Requirement: A wrongly copied ticket is copied again

When the address or the ticket of an upload has not the right shape, the block SHALL send nothing and say to copy both again and to run the command once more. The server's refusal of a ticket that it does not know SHALL name the comparison with the reply as the first step, and SHALL NOT tell whether the ticket was used, expired or unknown. The shipped text SHALL allow one repeat, and only then a new upload.

#### Scenario: A character is missing or is no hexadecimal digit

- **WHEN** the ticket in the command lacks one character, or holds a letter that is no hexadecimal digit
- **THEN** the block sends nothing and says that the address or the ticket was not copied exactly
- **AND** the same command with the exact ticket keeps the file

#### Scenario: One digit is another digit

- **WHEN** the ticket in the command has one wrong hexadecimal digit
- **THEN** the server refuses it, keeps no byte, and says to compare the ticket with the reply first
- **AND** the same command with the exact ticket keeps the file

### Requirement: The status tells that the server of an upload has ended

The status of a local upload SHALL tell when the process that the upload needs has ended: over stdio the process that issued it, and on a local HTTP server the process that a send was arriving at. It SHALL then name the save called again as the next step, and SHALL NOT say that a file is still arriving or may still arrive. Where a save had begun and its outcome cannot be proven, the status SHALL say that it is not known. A process whose end cannot be proven SHALL count as running.

#### Scenario: The stdio server was started again before the send

- **GIVEN** an upload of a stdio process that has ended
- **WHEN** the assistant reads the status through the next process
- **THEN** it says that the file is not kept because the server that opened the upload has stopped, and to call the save again

#### Scenario: The server ended during the send

- **WHEN** the process ended after a send began and before any save did
- **THEN** the status says the same, and not that the file is still arriving

### Requirement: A local send that cannot connect is told plainly

After a send to a loopback address that could not connect, the shipped text SHALL tell the assistant to read the status of the upload and to go by it where the file arrived or the upload has ended. Where nothing arrived, the assistant SHALL ask once for the command outside the sandbox, where the client offers that. Else it SHALL give the link to the upload's page, where there is one, or say that the file is not kept.

#### Scenario: The answer was lost

- **GIVEN** a send that stored the file and ended without its answer
- **WHEN** the assistant reads the status
- **THEN** it tells the person that the file is saved

#### Scenario: The sandbox blocks the address

- **GIVEN** a shell that cannot reach `127.0.0.1`, a client with no way to allow it, and a server without the page
- **WHEN** the send step fails to connect
- **THEN** the assistant says that the file is not kept, and does not say to try again later

### Requirement: A local reply names no step that the install refuses

In the reply of a local upload and in the file guide that a local install serves, the step for a client without a shell SHALL name no call that the install refuses. Where the install has no page for the file, the step SHALL say that the file is not kept.

#### Scenario: A chat app without a shell, before the page exists

- **WHEN** the assistant reads the step for a client without a shell
- **THEN** the step does not name `upload_files`, and says that the file is not kept

### Requirement: The person can send a local file from a page

Where the server offers the page of an upload, a local install SHALL offer it at its own address, in the reply of each save with `upload`. The shipped text SHALL give the person the link where the client has no shell or the send could not connect. A send that the person refused SHALL NOT lead to the link.

#### Scenario: A client without a shell

- **WHEN** the person opens the link and picks the file
- **THEN** the file is saved by the call that opened the upload

#### Scenario: The person refused the command

- **WHEN** the person refuses the send step
- **THEN** the assistant says that the file is not kept and offers no link by itself

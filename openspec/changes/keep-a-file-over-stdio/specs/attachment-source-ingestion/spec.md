## ADDED Requirements

### Requirement: A stdio upload call answers with one local line

When a proven stdio request of the owner, without an authorization session, calls `save_source` with `upload`, the server SHALL run the save's own validation, record the save privately and reply with one shell line and a private drop folder. The line SHALL carry no save argument but the path. The reply SHALL say what to tell the person when no shell can run it. Any other caller without a verified session, a read-only vault and native Windows SHALL get a refusal and no line.

#### Scenario: An agent keeps a PDF over stdio

- **WHEN** an agent calls `save_source` with `upload` for a PDF over stdio and runs the line
- **THEN** one Source holds the PDF's exact bytes with the call's title and kind
- **AND** the line prints "Saved <title>." and exits 0

#### Scenario: The call would be refused

- **WHEN** the call carries an argument that the save refuses
- **THEN** the reply is that refusal, and no folder or line exists

#### Scenario: Nobody runs the line

- **WHEN** the call names any path and the ticket ends without a run
- **THEN** the server has opened no file at that path, stored nothing and removed the folder

#### Scenario: A caller that is not the stdio owner

- **WHEN** a REST key caller or an HTTP caller without a session sends `upload`
- **THEN** it gets the refusal that names the inline argument, and no line

### Requirement: The stdio server commits the copied file itself

The server SHALL take only a completed copy from the call's own folder, open it once without following a link, and accept only a regular file that its user owns. It SHALL hold the exact bytes and commit the bound save in its own process, as an HTTP arrival does. One ticket SHALL have at most one committed save.

#### Scenario: A store-mode vault

- **WHEN** the vault is in store mode and the agent runs the line
- **THEN** the save commits through the live server

#### Scenario: The copy is cut off

- **WHEN** the copy stops before it is complete
- **THEN** the server takes nothing, and the line says that the file is not kept

#### Scenario: A link in the drop folder

- **WHEN** the completed name is a symbolic link
- **THEN** the server refuses it and stores nothing

### Requirement: The local line reports one honest outcome

The line SHALL print one plain outcome sentence and exit 0 only when the save committed. After a bounded wait without an answer, it SHALL say that the outcome is not known yet and that the same line is safe to run again. A refused save SHALL carry the sentence of an HTTP arrival, and SHALL NOT say that nothing is kept while the service keeps a copy.

#### Scenario: The line runs twice

- **WHEN** the first run committed and the agent runs the line again before the ticket ends
- **THEN** the second run prints the first outcome and saves nothing

#### Scenario: The shell cannot reach the folder

- **WHEN** the server runs in a container and the line runs on the host
- **THEN** the line says that the file is not kept and exits non-zero

#### Scenario: The file is gone

- **WHEN** the path names no file when the line runs
- **THEN** the line says that the file is not kept and why, and exits non-zero

## MODIFIED Requirements

### Requirement: Exact-byte guidance states client capabilities

Tool guidance SHALL direct agents to original handles or upload handoffs for material they did not author.
The CLI SHALL refuse traversal, symlinks and special files outside its selected read root.
The service SHALL receive bytes rather than a caller-selected server path.
Cloud without a gateway bridge, and stdio where it offers no local line, SHALL report that limitation explicitly.

#### Scenario: A file path escapes the selected root

- **WHEN** the CLI receives a traversal path or symlink through handoff mode
- **THEN** it refuses before sending bytes
- **AND** no server path is opened on the caller's behalf

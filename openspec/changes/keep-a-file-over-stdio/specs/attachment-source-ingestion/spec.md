## ADDED Requirements

### Requirement: A first stdio upload call answers with a copy line

When a proven stdio request of the owner, without an authorization session, calls `save_source` with `upload` and no copy is in place, the server SHALL run the save's own validation, write nothing to the vault and reply "The file is not kept yet." with one copy line. The reply SHALL state the size limit, tell the agent to send the same call again, and say what to tell the person if the line cannot run. The server SHALL NOT open the path. No status read applies.

#### Scenario: The call would be refused

- **WHEN** the call carries an argument that the save refuses
- **THEN** the reply is that refusal and holds no line

#### Scenario: Nobody runs the line

- **WHEN** the call names any path and nobody runs the line
- **THEN** the server has opened no file at that path and stored nothing

#### Scenario: The same call is repeated without a copy

- **WHEN** the agent sends the call again and no copy is in place
- **THEN** the reply says again that the file is not kept yet, and never replays an earlier reply

### Requirement: The same stdio call saves the copy

When the copy is in place, the same call SHALL save its exact bytes in the serving process and answer as a save with an attached file does. It SHALL take the copy once, through one open that follows no link, and accept only a regular file that the server's user owns. After a refusal that committed and kept nothing, the copy SHALL stay for a corrected call until it expires.

#### Scenario: An agent keeps a PDF over stdio

- **WHEN** an agent sends the call, runs the line and sends the same call again
- **THEN** one Source holds the PDF's exact bytes with the second call's title and kind

#### Scenario: A store-mode vault

- **WHEN** the vault is in store mode
- **THEN** the second call commits through the live server

#### Scenario: Two runs of the line overlap

- **WHEN** a second run starts while the first still copies
- **THEN** every copy that a call can take holds the complete bytes of one run

#### Scenario: The copy is cut off

- **WHEN** the copy stops before it is complete
- **THEN** the next call answers that the file is not kept yet

#### Scenario: A refused call is corrected

- **WHEN** the second call is refused for its kind and the agent sends it with a valid one
- **THEN** the corrected call saves the file without another copy

### Requirement: Stdio offers the line only where it can work

A caller without a verified session that is not the proven stdio owner, a read-only vault and a server on native Windows SHALL get a refusal and no line. The line SHALL check the folder, the file and its size before it copies, and SHALL say that the file is not kept when a check fails. A copy that no call took SHALL be removed within a stated time, also after the server has crashed.

#### Scenario: A caller that is not the stdio owner

- **WHEN** a REST key caller or an HTTP caller without a session sends `upload`
- **THEN** it gets the refusal that names the inline argument, and no line

#### Scenario: The shell cannot reach the folder

- **WHEN** the server runs in a container and the line runs on the host
- **THEN** the line says that the file is not kept and exits non-zero

#### Scenario: The file is above the limit

- **WHEN** the file is larger than the limit
- **THEN** the line copies nothing and says that the file is not kept

#### Scenario: The server crashed with a copy in place

- **WHEN** the next stdio server of the same user starts
- **THEN** it removes the abandoned folder and leaves the folder of a live server

## MODIFIED Requirements

### Requirement: Exact-byte guidance states client capabilities

Tool guidance SHALL direct agents to original handles or upload handoffs for material they did not author.
The CLI SHALL refuse traversal, symlinks and special files outside its selected read root.
The service SHALL receive bytes rather than a caller-selected server path.
Cloud without a gateway bridge, and stdio where it offers no copy line, SHALL report that limitation explicitly.

#### Scenario: A file path escapes the selected root

- **WHEN** the CLI receives a traversal path or symlink through handoff mode
- **THEN** it refuses before sending bytes
- **AND** no server path is opened on the caller's behalf

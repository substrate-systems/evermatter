## ADDED Requirements

### Requirement: A stdio upload call answers with one local line

When the local owner calls `save_source` with `upload` over stdio, the server SHALL run the save's own validation and reply with one line that runs `evermatter keep-file` in the agent's shell. The line SHALL name the server's interpreter, its vault, the path, the validated arguments and a fresh idempotency key, each quoted. The server SHALL NOT open the path. Any other caller without a verified HTTP session SHALL keep the refusal.

#### Scenario: An agent keeps a PDF over stdio

- **WHEN** an agent calls `save_source` with `upload` for a PDF over stdio and runs the line
- **THEN** one Source holds the PDF's exact bytes with the call's title and kind
- **AND** the command prints "Saved <title>." and exits 0

#### Scenario: The call would be refused

- **WHEN** the call carries an argument that the save refuses
- **THEN** the reply is that refusal and holds no line

#### Scenario: The path names a file that the server could read

- **WHEN** the call names any path and nobody runs the line
- **THEN** the server has opened no file and stored nothing

#### Scenario: A caller that is not the stdio owner

- **WHEN** a REST key caller or an HTTP caller without a session sends `upload`
- **THEN** it gets the refusal that names the inline argument, and no line

### Requirement: The local line keeps the file or says that it did not

`evermatter keep-file` SHALL read one regular file once, refuse a symlink or a special file, and run the save with the file's exact bytes under the line's idempotency key. It SHALL print one plain outcome sentence and exit 0 only when the save committed. A refused save SHALL leave no held copy. An unknown outcome SHALL be reported as unknown, and SHALL name a second run of the line as the safe next step.

#### Scenario: The line runs twice

- **WHEN** the first run committed and the agent runs the line again
- **THEN** the second run reports the first run's Source and saves nothing

#### Scenario: The file is gone

- **WHEN** the path names no file when the line runs
- **THEN** the command says that the file is not kept and why, exits non-zero and stores nothing

#### Scenario: The shell has another vault in its environment

- **WHEN** the agent's shell names a different vault than the server serves
- **THEN** the Source lands in the server's vault

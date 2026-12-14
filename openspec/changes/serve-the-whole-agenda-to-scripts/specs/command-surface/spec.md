## ADDED Requirements

### Requirement: The agenda subcommand reads the census without a vault
The CLI SHALL provide `evermatter agenda`. It SHALL post to `/api/read_agenda` with the local token and print
one JSON object. The CLI SHALL dispatch it before any vault binding and before runtime bootstrap. Its code SHALL
import neither the command registry nor vault code, and it SHALL NOT open, list or create any path under the
configured vault.

#### Scenario: A vault path in the environment stays untouched
- **WHEN** a script runs `evermatter agenda` with `EVERMATTER_VAULT_PATH` set to a path that does not exist
- **THEN** the service answers, the CLI prints one JSON object and exits 0, and the path still does not exist

### Requirement: The agenda subcommand finds the listener as the hooks do
`evermatter agenda` SHALL find the local listener through the shared local listener helper, which the hooks also
use. When the helper finds no usable token or port, it SHALL report the cause.

#### Scenario: The listener port from the service's settings
- **WHEN** `EVERMATTER_LOCAL_PORT` is not set and the service's `service.env` names the port
- **THEN** the subcommand finds the listener on that port, as the hooks do

### Requirement: The agenda subcommand works under one deadline
`evermatter agenda` SHALL run under one deadline, counted from the entry module's first statement. The deadline
SHALL be 18 seconds by default. `--deadline` SHALL lower it and SHALL refuse a higher value as a usage error. The
CLI SHALL set the socket's timeout to the time that remains before each socket read, so the deadline bounds the
whole call.

#### Scenario: A lower deadline
- **WHEN** a script runs `evermatter agenda --deadline 5` and the service has not answered after 5 seconds
- **THEN** the CLI prints `{success: false, error: {code: "AGENDA_DEADLINE_PASSED", ...}}` and exits 1

#### Scenario: A slow answer
- **WHEN** the service sends its answer slowly and the last byte arrives after the deadline
- **THEN** the CLI prints the error envelope with `AGENDA_DEADLINE_PASSED` and exits 1

#### Scenario: A higher deadline
- **WHEN** a script runs `evermatter agenda --deadline 30`
- **THEN** the CLI refuses the flag and exits 2

### Requirement: The agenda subcommand exits 1 only when it gets no census
`evermatter agenda` SHALL exit 0 and print the service's success envelope whenever the service answers with
success, `complete: false` included. It SHALL exit 1 with one JSON error envelope only when the service is
unreachable, refuses the caller, or the deadline passes. It SHALL exit 2 on a usage error.

#### Scenario: A partial census
- **WHEN** the service answers with `complete: false` because a collection is warming
- **THEN** the CLI prints the success envelope and exits 0

#### Scenario: The service is stopped
- **WHEN** nothing listens on the port
- **THEN** the CLI prints the error envelope with `LOCAL_SERVICE_UNREACHABLE` and exits 1

#### Scenario: No usable listener settings
- **WHEN** no token file is set, the token file cannot be read, the token is empty, or no port is set in the
  environment or in `service.env`
- **THEN** the CLI prints the error envelope with `LOCAL_SERVICE_UNREACHABLE` and the cause that the shared
  helper reports, and exits 1

#### Scenario: The token is wrong
- **WHEN** the listener refuses the token with HTTP 401
- **THEN** the CLI prints the error envelope with `LOCAL_SERVICE_REFUSED` and exits 1

#### Scenario: The service refuses the caller
- **WHEN** the service answers with `AGENDA_BOUNDARY_UNREADABLE`
- **THEN** the CLI prints that envelope unchanged and exits 1

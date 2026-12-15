## ADDED Requirements

### Requirement: The agenda subcommand reads the census without a vault
The CLI SHALL provide `evermatter agenda`. It SHALL post to `/api/read_agenda` with a local credential and print
one JSON object. The CLI SHALL dispatch it before any vault binding and before runtime bootstrap. Its code SHALL
import neither the command registry nor vault code, and it SHALL NOT open, list or create any path under the
configured vault. Reading and writing the session store to open its own session is not vault access.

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
CLI SHALL end the listener lookup, the request, and its own session's setup and cleanup, by the deadline,
however slowly the service answers. A session store that stops answering is outside this bound: then nothing prints until it answers.

#### Scenario: The own session's steps share the deadline
- **WHEN** the command opens its own session
- **THEN** the setup, the mint and the request end by the deadline less a cleanup reserve of one second, or a
  quarter of a shorter deadline, and the cleanup ends by the deadline: while the session store answers, at most
  18 seconds in all, inside a 20-second scheduler budget

#### Scenario: A stuck setup answers by the deadline
- **WHEN** the command opens its own session and reading its settings or its port hangs
- **THEN** the CLI prints the error envelope with `AGENDA_DEADLINE_PASSED` by the deadline, says that it sent no
  request, sends none and exits 1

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
unreachable, refuses the caller, the deadline passes, it cannot mint its own session, or the request fails in any
other way, which it SHALL answer with `AGENDA_READ_FAILED`. It SHALL never print a traceback. It SHALL exit 2 on
a usage error.

#### Scenario: An unexpected error during the request
- **WHEN** the request raises an error that is neither a connection failure nor a timeout
- **THEN** the CLI ends its own session first, then prints the error envelope with `AGENDA_READ_FAILED` naming
  the error's type only, and exits 1

#### Scenario: A partial census
- **WHEN** the service answers with `complete: false` because a collection is warming
- **THEN** the CLI prints the success envelope and exits 0

#### Scenario: The service is stopped
- **WHEN** nothing listens on the port
- **THEN** the CLI prints the error envelope with `LOCAL_SERVICE_UNREACHABLE` and exits 1

#### Scenario: No usable listener settings
- **WHEN** the token file that is set cannot be read or holds no token, or no port is set in the environment or
  in `service.env` while a token file or the session settings are found
- **THEN** the CLI prints the error envelope with `LOCAL_SERVICE_UNREACHABLE` and the cause that the shared
  helper reports, `token_file_unreadable`, `token_empty` or `no_port`, and exits 1

#### Scenario: No token file and no session settings
- **WHEN** no token file is set, and the session settings are neither in the environment nor in a `service.env`
  that this user can read, whether or not a port is set
- **THEN** the CLI prints the error envelope with `LOCAL_SESSION_UNAVAILABLE`, cause `session_settings` and the
  token-file remedy, sends no request and exits 1

#### Scenario: The token is wrong
- **WHEN** the listener refuses the token with HTTP 401
- **THEN** the CLI prints the error envelope with `LOCAL_SERVICE_REFUSED` and exits 1

#### Scenario: The listener's door refuses the call
- **WHEN** the local listener answers HTTP 403, which its door sends only for its own ingress check, before it
  reads any credential
- **THEN** the CLI prints the error envelope with `LOCAL_SERVICE_REFUSED`, whose message names that refusal and
  no token or session settings remedy, and exits 1

#### Scenario: The service refuses the command's own session
- **WHEN** the listener refuses the session the command opened with HTTP 401
- **THEN** the CLI prints the error envelope with `LOCAL_SERVICE_REFUSED` and cause `session_settings_differ`
- **AND** the message says that the command and the running service read different session settings, and names
  unsetting the overriding environment settings, `FASTMCP_HOME` among them, restarting the service, or running
  the command as the service's user, not a token file
- **AND** the command still revokes and deletes its session, and exits 1

#### Scenario: The service refuses the caller
- **WHEN** the service answers with `AGENDA_BOUNDARY_UNREADABLE`
- **THEN** the CLI prints that envelope unchanged and exits 1

### Requirement: The agenda subcommand opens its own expiring session when no token file is set
When `EVERMATTER_LOCAL_TOKEN_FILE` is not set, `evermatter agenda` SHALL mint in process an expiring local owner
session labelled `agenda-read`, through the authority of `evermatter auth issue-local`. It SHALL use it for its
one request, revoke it afterwards, and never write or print its token.

#### Scenario: The command mints, uses and revokes its own expiring session when no token file is set
- **WHEN** a script runs `evermatter agenda` with no token file set, and the service's settings are in
  `service.env`
- **THEN** the request carries a new local session labelled `agenda-read` that expires after the deadline, the
  CLI prints the census and exits 0, the session is revoked afterwards, and the token appears in no output

#### Scenario: The session is revoked when the request fails
- **WHEN** the request with the command's own session raises an error
- **THEN** the CLI revokes and deletes the session before it answers

#### Scenario: A later call removes what a killed run left
- **WHEN** an earlier run was killed after its mint, so its session and family stayed in the store, and both
  have expired
- **THEN** the next call removes their records and ledger entry, up to three such sessions per call, and leaves
  every session it did not mint as it was

#### Scenario: Ended agenda sessions leave no records behind
- **WHEN** a script runs `evermatter agenda` with no token file set many times
- **THEN** after each call the session store holds no record of that call's session or its refresh family, and
  every session the command did not mint stays as it was

#### Scenario: The family expires with the session
- **WHEN** the command mints its own session
- **THEN** its refresh family carries the same expiry, and the store holds no active record of it without one

#### Scenario: A failed revoke keeps the census
- **WHEN** the service answers with a census and the session store refuses the revoke
- **THEN** the CLI prints the census with `diagnostics.local_session` naming the session id, its expiry and
  `evermatter auth revoke`, and exits 0

#### Scenario: An expired session is refused
- **WHEN** a request presents a session that the command minted and the session's expiry has passed
- **THEN** the local listener refuses it, whether or not it was revoked

#### Scenario: A mint failure answers an error naming what to fix
- **WHEN** the CLI cannot mint its own session, because a setting such as `EVERMATTER_JWT_SIGNING_KEY` is
  missing, the user cannot read the service's `service.env`, or the session store is unavailable
- **THEN** the CLI prints the error envelope with `LOCAL_SESSION_UNAVAILABLE` and cause `session_settings` or
  `session_store`, never a traceback
- **AND** the message names what failed and leads its remedy with setting `EVERMATTER_LOCAL_TOKEN_FILE` or
  running the command as the service's user, and never suggests handing the caller the signing key or loosening
  the settings file's permissions
- **AND** the CLI sends no request and exits 1

#### Scenario: A token file, when set, is used
- **WHEN** a script runs `evermatter agenda` with `EVERMATTER_LOCAL_TOKEN_FILE` set
- **THEN** the request carries the token from that file, and the CLI mints no session

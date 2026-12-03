## ADDED Requirements

### Requirement: Install stamps each profile's release beside the hook scripts

On every install or refresh that wires a settings file, `install-hook` SHALL write or merge one stamp file, `evermatter-hook-stamp.json`, beside the hook scripts. It SHALL hold one entry per absolute settings path: the release that copied the hooks, the client, hook directory and settings path, the hook home, and any activation mode. The write SHALL be atomic, private and keep other entries. A failed write SHALL warn and SHALL NOT fail the install.

#### Scenario: Two profiles share a hook directory
- **WHEN** `install-hook` runs for two settings files that share one hook directory
- **THEN** the stamp holds one entry for each absolute settings path
- **AND** a later install for one profile leaves the other's entry unchanged

#### Scenario: A stamp that cannot be written does not fail the install
- **WHEN** the stamp file cannot be written
- **THEN** the install wires the hooks, reports a warning and succeeds

### Requirement: A failed stamp write is shown wherever the install runs

Every command that wires hooks and discards the install report, `install-hook --client all`, `setup` and the rename migration, SHALL show the warning from a failed stamp write. The person then knows that the profile will not be reminded when its hooks go stale.

#### Scenario: The all-clients install and setup show the warning
- **WHEN** the stamp file cannot be written during `install-hook --client all` or `setup`
- **THEN** the command shows the warning that names the stamp file

### Requirement: The stamp names the service from the profile's own registration

An entry SHALL hold the `/health` URL of the service that Evermatter's own MCP registration names in the profile that the settings path names. For Claude Code that file is `~/.claude.json` for the default profile and `.claude.json` beside the settings file for any other. For Codex it is `config.toml` beside the hooks file. The installer SHALL NOT read the caller's `CLAUDE_CONFIG_DIR`. With no registration, or a server that is not HTTP, the entry SHALL omit the URL.

#### Scenario: The registration comes from the named profile
- **WHEN** the caller's `CLAUDE_CONFIG_DIR` names a different profile from `--settings`
- **THEN** the entry's `/health` URL comes from the registration in the profile that `--settings` names

### Requirement: The stamp names how to upgrade this install

An entry SHALL hold the route that the running interpreter shows: a managed service host, an editable checkout, a uv tool, pipx, a wheel in a venv that has pip, or unknown. It SHALL hold the data that prints the route's pinned command: the running interpreter for an editable or pip route, none for a managed route. A uv tool entry SHALL keep the receipt's extras and `--with` requirements. A wheel outside a venv, a venv without pip, or a route the command cannot restate SHALL be unknown.

#### Scenario: A uv tool keeps its extra requirements
- **WHEN** `install-hook` runs from a uv tool whose receipt lists the package and one `--with` requirement
- **THEN** the entry's route is a uv tool that names the package and that requirement

#### Scenario: A wheel with no safe upgrade command is unknown
- **WHEN** `install-hook` runs from a wheel outside a venv, or from a venv without pip
- **THEN** the entry's route is unknown

### Requirement: The retrieve hook tells a session once when its hooks are older than the service

On a session's first substantive prompt, in every activation mode, the retrieve hook SHALL compare the stamp's release with the `/health` version, as dotted numbers. When the stamp is older, the hook SHALL add one line that names both releases and this machine's refresh: the route's upgrade pinned to the service's release, then `install-hook` with this profile's hook directory, settings path, activation mode and hook home.

#### Scenario: A stale hook names the exact refresh
- **WHEN** the stamp is older than the service and the route is a uv tool
- **THEN** the context holds one line with both releases, the pinned `uv tool install --force` command, then `install-hook` with this profile's `--hook-dir`, `--settings`, `--activation-mode` and `--hook-home`

### Requirement: A managed or unknown route gets a refresh that upgrades nothing it should not

A managed route SHALL give only `install-hook`, run as `evermatter install-hook`. It SHALL NOT name an interpreter path, because a managed release's interpreter lives in a `releases/<id>` directory that the next upgrade removes. It SHALL NOT name an upgrade. An unknown route SHALL give `install-hook` and a pointer to the install docs.

#### Scenario: A managed host is never told to upgrade its live service
- **WHEN** the stamp is older than the service and the route is managed
- **THEN** the line gives only the `evermatter install-hook` command

#### Scenario: A managed host's line never names a release interpreter
- **WHEN** `install-hook` ran from an interpreter inside a `releases/<id>` directory on a managed host
- **THEN** the stamp holds no interpreter for the route
- **AND** the line gives `evermatter install-hook`, with no `releases` path

#### Scenario: An unknown route points to the install docs
- **WHEN** the stamp is older than the service and the route is unknown
- **THEN** the line gives the install docs pointer, then the `install-hook` command

### Requirement: The hook finds its entry by its settings path or its hook home

The hook SHALL find its entry by the settings path in its hook home. When that misses, because `--hook-home` names a directory other than the settings file's, it SHALL use the one entry that records its hook home. With none or several, it SHALL stay silent.

#### Scenario: A hook home that is not the settings directory still finds its entry
- **WHEN** `--hook-home` names a directory other than the settings file's directory
- **THEN** the hook finds the entry that records that hook home and tells the session

### Requirement: The retrieve hook stays silent and asks little when it cannot tell

The hook SHALL add no line, and send no request where it has no URL, when this profile has no stamp entry, when `CLAUDE_PLUGIN_ROOT` is set, or when the entry has no URL. It SHALL add no line when the service does not answer or the releases match or have no order. It SHALL send at most one `/health` request a day per hook home, bounded to one second, and cache the answer or the failure. Each session SHALL be told at most once, from the cache. The Cloud hook archive SHALL hold no such request.

#### Scenario: Nothing to say adds no line
- **WHEN** the releases match, or the service is unreachable, or the profile has no stamp entry
- **THEN** the hook adds no line

#### Scenario: A plugin install stays silent
- **WHEN** `CLAUDE_PLUGIN_ROOT` is set
- **THEN** the hook adds no line and sends no request

#### Scenario: The service is asked once a day per hook home
- **WHEN** a second session starts the same day
- **THEN** the hook sends no new request and tells that session from the cache
- **AND** the first session is not told again on its next prompt

### Requirement: The check sends nothing it cannot record and reads no request in flight as a result

The hook SHALL save the attempt time, in a field apart from the result, before it sends the request, and SHALL send none when that save fails. Only a finished check SHALL set the result. A session that finds an attempt less than 30 seconds old and no fresh result SHALL send no request, mark nothing and add no line, and SHALL try again on its next prompt.

#### Scenario: A state that cannot be saved sends no request
- **WHEN** the check's state file cannot be written
- **THEN** the hook sends no `/health` request on any prompt and adds no line

#### Scenario: A request in flight is not a cached failure
- **WHEN** a session prompts while another session's request to the same service is in flight
- **THEN** the hook sends no request, does not mark the session told and adds no line
- **AND** the session's next prompt reads the finished check and tells it from the cache

#### Scenario: A request that never finished is asked again
- **WHEN** a recorded attempt is older than 30 seconds and no result follows it
- **THEN** the next prompt sends a new request

### Requirement: The check runs inside the retrieval budget and marks a session only with its line

The hook SHALL run the check after the retrieval ladder and send the request only with its full one-second bound left in the ladder's budget; with less, it SHALL send and mark nothing. It SHALL mark a session told only in the write just before it returns the line, and SHALL drop the line when that write fails.

#### Scenario: A check with no time left marks nothing
- **WHEN** the retrieval ladder leaves less than the request's one-second bound in the budget
- **THEN** the hook sends no request, marks no session, and tries again on the next prompt

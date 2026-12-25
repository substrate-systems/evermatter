# folder-settings Specification

## Purpose

A `.env` belongs to the project whose folder holds it. This capability says which process may take its settings from the `.env` of the folder it runs in, and what a person is told about a file that is left out.

## Requirements

### Requirement: Only the operator's folder gives settings to a command or a stdio server

`doctor`, `auth`, `setup`, `setup --remote` and a server on the stdio transport SHALL take settings from the `.env` of the folder they run in only when that folder counts. A folder counts when it is the running package's source checkout, the installed service's recorded working directory, or the one that the process environment names in `EVERMATTER_FOLDER_ENV`. What the folder contains MUST NOT make it count. A `.env` inside a vault MUST stay refused.

#### Scenario: Another project's folder

- **WHEN** an installed package runs one of these commands or a stdio server in a folder that does not count, also when that folder is a clone of this project
- **THEN** no line of the folder's `.env` reaches its settings

#### Scenario: The running checkout

- **WHEN** one of these commands runs in the source checkout that its own package is loaded from
- **THEN** it reads that folder's `.env`

#### Scenario: The installed service's folder

- **WHEN** the installed service's systemd user unit, launch agent or Windows service entry records the folder as its working directory, and that record lies outside the folder
- **THEN** one of these commands in that folder reads its `.env`
- **AND** only a service under the default name counts

#### Scenario: The caller asks

- **WHEN** the process environment sets `EVERMATTER_FOLDER_ENV` to the folder's full path
- **THEN** one of these commands or a stdio server in that folder reads its `.env`
- **AND** a relative path, or the same line in a file, has no effect

### Requirement: Each process takes its own part of a file that counts

A stdio server SHALL take every line of a `.env` that counts. `doctor` and `setup --remote` SHALL take every line but `FASTMCP_*`, `auth` SHALL take the `EVERMATTER_*` lines, also under their older names, and `setup` SHALL take `EVERMATTER_BASE_URL`. A `FASTMCP_ENV_FILE` line and an `EVERMATTER_FOLDER_ENV` line SHALL have no effect in any `.env`.

#### Scenario: A line that names another setting

- **WHEN** a file that counts holds `${NAME}` or `${NAME:-default}`, no line above it sets NAME, and the environment does
- **THEN** the setting takes the value of NAME
- **AND** the questions of `setup --remote` show a value as the file writes it

### Requirement: An HTTP server reads the folder it starts in

A server on an HTTP transport SHALL read the `.env` of its working folder, because its operator chooses that folder. A cloud cell SHALL read none. What a hosted cell reads is for `hosted-tenant-cell` to say. A managed worker SHALL keep the vault and state folder that its service manager gives it. Every entry point that serves HTTP SHALL decide whether the file counts before fastmcp loads.

#### Scenario: HTTP start

- **WHEN** an HTTP server that is neither a cloud cell nor a hosted cell starts in a folder outside every vault that holds a `.env`
- **THEN** it takes its settings from that file, and `${NAME}` in it takes its value from the environment

#### Scenario: A managed worker

- **WHEN** a managed worker starts in a folder whose `.env` names another vault or state folder
- **THEN** it keeps the vault and state folder of its service manager and takes the other settings from the file

### Requirement: A file that is left out is named

`doctor`, `auth`, `setup` and a stdio server SHALL name a `.env` that they leave out once on stderr when it holds a setting of this product that the process would take, or, for a stdio server, a setting of fastmcp, and MUST NOT show a value. `setup` does so only when it looks for a service address there. A stdio server SHALL write the same line into its log, and `doctor` SHALL report it for the folder it runs in. A `.env` inside a vault is not named this way.

#### Scenario: A file with settings of this product

- **WHEN** `doctor` or a stdio server leaves out a `.env` that sets `EVERMATTER_VAULT_PATH` to another vault
- **THEN** stderr names the file, that setting and `EVERMATTER_FOLDER_ENV` once

#### Scenario: A file without a setting that the process would take

- **WHEN** one of them leaves out a `.env` without such a setting, for example one with lines of another program only, or `doctor` one with `FASTMCP_*` lines only
- **THEN** it says nothing about the file

### Requirement: The message gives the safe way first

A message about a file that is left out SHALL give the way to go on without the file first, and then how to ask for the file on the condition that the folder is the reader's own. A command that stops SHALL print its reason once and no second message about the file.

#### Scenario: A stdio server has no vault

- **WHEN** the file sets `EVERMATTER_VAULT_PATH` and the server has no vault
- **THEN** the message says to set `EVERMATTER_VAULT_PATH` in the environment that starts the server, and then how to ask for the file

#### Scenario: An auth command lacks a setting

- **WHEN** an `auth` command stops for lack of a setting in a folder whose unused `.env` holds settings that it would take
- **THEN** the one message says what is missing, names the file once and gives the safe way first

### Requirement: The line to paste holds the folder's path as the shell reads it

A line that asks for a folder's file SHALL quote the path for the shell it is written for: a POSIX shell, or PowerShell on Windows, which reads five characters as a single quote. When the path holds a character that does not print, `&`, `^` or `%` on Windows, or a backslash on another system, the command SHALL print a sentence with the escaped path and no line.

#### Scenario: A path with a typographic quote on Windows

- **WHEN** the folder's path holds U+0027, U+2018, U+2019, U+201A or U+201B
- **THEN** the PowerShell line doubles that character, and running the line sets the setting to the folder's path

### Requirement: Every other command is silent about the folder's file

A command that takes its vault and state folder from the environment or its command line, such as `remember` or `ask_memory`, SHALL say nothing about the folder's `.env` and SHALL NOT stop because of it. Its CPU thread and worker limits SHALL come from that file only when the folder counts. `agenda` SHALL read no such file unless `FASTMCP_ENV_FILE` in the environment names it. The backup and media jobs of a cloud cell SHALL read none.

#### Scenario: A read and a write in a folder that names another vault

- **WHEN** `remember` or `ask_memory` runs in a folder whose `.env` names another vault, with or without `EVERMATTER_FOLDER_ENV`
- **THEN** it uses the vault that the environment names and says nothing about the file

### Requirement: Removing a retained replica does not guess the vault

`doctor --remove-retained-replica` removes the old copy of the collections that a relayout keeps. It SHALL stop with exit code 2 before it removes anything when an unused `.env` names another vault or state folder than the one in use, or when its line for one needs a name from the environment other than `HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA` or `PROGRAMDATA`, unless the command line names the vault.

#### Scenario: The unused file names another vault

- **WHEN** the command runs without `--vault` in a folder whose unused `.env` names another vault
- **THEN** it exits with code 2, names the setting and `--vault`, and removes nothing

#### Scenario: The unused file's line needs the environment

- **WHEN** the vault line of that file holds a `${NAME}` other than those five, no line above it sets NAME, and it gives no default
- **THEN** the command exits with code 2, says that it cannot tell which vault the line means, names `--vault`, and removes nothing

### Requirement: Remote setup stops at a file that it may not use

`setup --remote` SHALL stop with exit code 2 and write nothing when the folder does not count and its `.env` holds a setting of this product, of fastmcp or of a GitHub OAuth App. It SHALL print the reason, as its other output, on stdout.

#### Scenario: Another project's GitHub OAuth App

- **WHEN** `setup --remote` runs in a folder that does not count and whose `.env` sets `GITHUB_CLIENT_ID`
- **THEN** it exits with code 2, names the file and that setting without its value, and leaves the file as it was

#### Scenario: The written file would set something else

- **WHEN** the file of a folder that does not count holds no such setting, but with the lines of this setup added the server's reader would find in it another such setting or value than this setup writes
- **THEN** it exits with code 2 and leaves the file as it was

### Requirement: Remote setup prints a next step that works

When `setup --remote` writes a `.env` into a folder that does not count, it SHALL print the line that names the folder: before the command when it advises another run, and after a passed check for a later run or `doctor`. Its own check SHALL NOT call that file unused.

#### Scenario: The remote check fails after the file is written

- **WHEN** `setup --remote` has written the file and its check fails
- **THEN** the printed lines, run as printed in that folder, start setup with the file's values as defaults

#### Scenario: The remote check passes

- **WHEN** `setup --remote` has written the file and its check passes
- **THEN** one sentence says that a later run or `doctor` in that folder needs the line, and the line follows

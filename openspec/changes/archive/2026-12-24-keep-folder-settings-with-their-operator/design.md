# Design

## Context

Every in-process loader of the working folder's `.env` goes through `dotenv_guard`, which refuses a file inside a vault. This change adds the question whose folder it is.

## Goals / Non-Goals

**Goals:** one rule for all loaders; no setting taken from another project's folder; a person hears about an unused file only where it would have counted.

**Non-Goals:** the installer's `service.env`, a file that the caller names by its full path, and what an HTTP server reads.

## Decisions

### D1. The package's own location proves the checkout

The folder is the checkout when this package was loaded from `<folder>/src`. What the folder contains proves nothing, because a clone of the project contains the same files.

### D2. The service's own definition proves its folder

The record is `WorkingDirectory` in the systemd user unit, `WorkingDirectory` in the launch agent, and the `AppDirectory` value of the Windows service. `service.env` records no folder. A record that lies inside the folder, that cannot be read, or that needs the service manager's own expansion proves nothing. Only the default service name is read; another name needs D3.

### D3. The request names one folder

`EVERMATTER_FOLDER_ENV` holds a full path, not a switch: a switch in a shell profile would open every folder. The shared reader drops the name from every file, so only the process environment can hold it.

### D4. A process is an HTTP server only when it says so

The default is the strict rule. The command line's transport, the managed worker and the read door declare HTTP before the first setting is read.

### D5. Only a process that loads the file speaks about it

`doctor`, `auth`, `setup` and a stdio server load the folder's file, so they name one that they leave out when it holds a setting of this product that they would take, or, for a stdio server, a setting of fastmcp. Every other command takes its vault and state folder from the environment or its command line, whatever folder counts. For it, the advice to set `EVERMATTER_FOLDER_ENV` would be untrue, so it says nothing, and there is nothing to stop. Its CPU thread and worker limits follow the rule in silence. `agenda` and the cell jobs read no such file.

`doctor --remove-retained-replica` loads the file and then removes something without asking for the vault, so it stops when an unused file names another vault or state folder. `auth` compares session stores, `setup --remote` stops at a file that it may not use, and `setup` asks for its vault. A stdio server says the difference and goes on: its client gave it a vault, and exiting would leave the client without a server and the person without the reason.

A command that stops prints only its reason, so the reason names the file where that helps. Every message names the safe way first; for a server without a vault that is to set the vault in the environment that starts it. The way to use the file follows, after the condition that the folder and its file are the reader's own.

### D6. A file that counts is read as python-dotenv reads it

Its `${NAME}` takes the value of the environment, because the file is the operator's. A file that is only compared is read without the environment, except for the user's own folders. A line in it that needs any other name is unknown, and a command that writes or removes something stops at an unknown vault or store. Two lines have no effect in any `.env`: `EVERMATTER_FOLDER_ENV`, which only the environment may hold, and `FASTMCP_ENV_FILE`, which names a file that no check has seen. The service manager puts a line of `service.env` into the environment, where it has effect, so `auth` and `agenda` take the service's store as unknown when that file holds `FASTMCP_ENV_FILE` and names no store.

### D7. Paths from the file are compared as text

A path that only the file names is compared as text. The vault guard also resolves a plain local path.

## Risks / Trade-offs

- A person who relied on a folder's `.env` for commands must set one variable in the environment that starts the command or server → the message gives the name and the value, and `setup --remote` prints the line.
- `doctor` sees only the folder it runs in → the server's log holds the line for every other folder.

## Context

- A stdio server lives as long as its client's connection, and gets its settings from the client's configuration. The agent's shell does not have those settings.
- A store-mode vault accepts a commit only in the process that runs the store thread (`VAULT_STORE_SERVICE_REQUIRED` elsewhere).
- The HTTP route binds the validated save to a ticket record. The arrival saves the held bytes under a key derived from the ticket.
- `authorization_transport.is_stdio_request` proves a stdio request. The `mcp-local-stdio` label alone does not, because a call with no bound request also gets it.

## Decisions

### The shell copies, and the server commits

The agent's shell reads the file under the client's own permission policy. The server reads only its own drop folder. The save then runs where the server's `save_source` calls run, with its vault, lease, read-only state and locks.

A command that commits in its own process was rejected. It fails on a store-mode vault, and elsewhere it needs every setting of the server. A loopback listener was rejected, because `local-client-ingress` keeps it off by default.

### The drop folder

Each call gets its own folder, made with `mkdtemp` (mode 0700) under the server's temporary directory. Agent sandboxes commonly allow writes there and deny them in the state folder. The line copies to a `.part` name and renames it, so the server never reads a half copy. The server opens the renamed file once, without following a link, accepts only a regular file that its own user owns, and passes that handle to `held_uploads.hold`. It removes the copy when it holds the bytes, and the folder when the ticket ends or the server stops.

The cost is one temporary copy of the file. A full temporary disk fails the copy, and the line then says that the file is not kept.

### The line carries only a path and a folder

The validated save stays in the server's private record, as it does for an HTTP ticket. Titles and descriptions therefore reach neither the process list nor the reply's scrubber. The path uses the quoting that the HTTP line uses. The line runs no Python, so no module in the working folder can load.

### Waiting and reruns

The server watches a call's folder only until its ticket ends, and the live-ticket limit bounds the number of watches. The server writes the outcome into the folder. The line waits for it for a bounded time. After that, it says that the outcome is not known yet and that the same line is safe to run again. A run that finds a copy or an outcome in place copies nothing.

One ticket has one outcome. A file that the person edits after the first run needs a new call, as over HTTP.

### Who gets a line

The request must be proven stdio and resolve to the owner, with no authorization session, on a vault that this server may write. The server cannot tell whether the client has a shell. The reply therefore carries the sentence for the person when the line cannot run. In a container, the host shell finds no drop folder, and the line says that the file is not kept.

## Risks

- **The server stops while the line waits.** Nothing answers, so the line ends as unknown. A rerun finds no folder and says that the file's outcome is unknown and that a search shows whether it was saved.
- **A refused save.** The outcome is the sentence of the HTTP arrival. Where the service kept the save's input, it names the kept save, and it never says that nothing is kept while a copy exists.
- **A permanent shell approval.** A person who approves every such line approves later files too. The run text asks for no standing approval.

## Context

- A stdio server gets its settings from the client's configuration. The agent's shell does not have them.
- A store-mode vault accepts a commit only in the process that runs the store thread (`VAULT_STORE_SERVICE_REQUIRED` elsewhere).
- Over HTTP, the send itself saves the file, and the line prints the outcome. The change `keep-a-sandbox-file-in-one-step` chose that because a second call can be forgotten.
- `authorization_transport.is_stdio_request` proves a stdio request. The `mcp-local-stdio` label alone does not.

## Decisions

### Copy, then the same call again

The shell reads the file under the client's own permission policy, and the second call saves it in the serving process. The second call is an ordinary tool call. It has the caller's identity, the save's own refusals, its busy handling and its reply.

The alternative was a line that copies, waits for the server and prints the outcome. It saves one turn. It needs a watcher thread, a stored copy of the save, an outcome file, an expiry and a wait longer than some clients let a command run. A cut line then leaves the outcome unknown. Over HTTP the send's own answer carries the outcome, so that cost does not arise there.

The cost of this choice is the second call. The first reply leads with "The file is not kept yet." and ends with the instruction to send the same call again. Task 2.1 measures how often a real model stops before it. If it does, the choice is reopened.

### The call names the copy

The server process makes one private folder (`mkdtemp`, mode 0700). A copy's name there is derived from the path, the kept name and a random key of the process. The second call derives the same name, so nothing is stored between the calls, and the arguments of the second call are the ones that count.

### The line

The line uses `sh` tools only. It checks that the folder exists and is the user's own, that the path is a regular file and that its size is within the limit. It copies to a part name of its own run, then renames the part to the final name. Two overlapping runs therefore each publish a complete copy. The path uses the quoting of the HTTP line. Each failed check prints that the file is not kept, and why.

### Taking the copy

The second call renames the copy to a name of its own before it opens it, so two calls cannot take one copy. It opens it once without following a link, and accepts only a regular file that the server's user owns. It holds the bytes through `held_uploads.hold` inside one `job_binding`, and runs the save with the held file.

The copy goes when the save has committed or is queued with its own pinned input. After any other refusal the copy returns to its place, so a corrected call needs no second copy. The reply then says that the file is not kept, unless the service kept the save's input, which that reply names.

### Limits and cleanup

The limit is the one-request limit of the HTTP route, because the temporary directory can be memory. The media allowance check of that route runs before the hold. A copy that no call took is removed after one hour. The folder goes when the server stops. After a crash, the next stdio server of the same user removes folders whose lock is free, as `upload_stage.sweep` does.

## Risks

- **A reply is lost after the commit.** The same call again finds no copy and answers "not kept yet". The reply says that copying again is safe, because a save of bytes already kept answers "Already saved".
- **The file changes after the copy.** The save keeps the bytes as copied. The next run of the line replaces a copy that no call took.
- **A sandbox denies the temporary directory.** The line fails, and the reply already says what to tell the person.

# Design

## Context

An upload ticket is a bearer secret for one file. Its record holds the principal that asked for it and a digest, `binding`, made from that login's `client_binding` and `origin_session`. A claim recomputes the digest from the stored principal and asks whether the login still stands. A caller without a login has neither field, so `prepare_upload` refuses.

Two local installs exist, and their callers differ:

| Server | What proves the caller | Who the caller is |
| --- | --- | --- |
| Loopback HTTP without a sign-in | the service key as bearer; a foreign `Host` and `Origin` are refused | the holder of the key, not the owner |
| stdio | the open pipe: the client started this process | the owner |

A store-mode vault takes a commit only in the process that runs its store. So the bytes must arrive in that process.

## Decisions

### D1. The caller is proven when the upload is issued, and the record carries it from there

`upload` is accepted without a login in exactly two cases: `governance.authorization_transport.is_stdio_request` holds for the request, or the server is the loopback HTTP server without a sign-in and the request carried its service key. Every other caller without a login keeps today's refusal.

The binding of such an upload is `local:` and the SHA-256 of the stored principal's audience, surface and issuer family. The claim recomputes it from the record. It never asks whether the sending request is a proven caller, because that request is the shell's or the browser's own. In place of "does the login still stand" the claim asks:

- for the service key, whether the key that the server accepts now gives the same issuer family. A new key ends the open uploads.
- for stdio, whether the vault is the one that the record names.

Nobody's audience changes. The holder of the service key gets no right that the key did not give before.

An earlier draft bound the ticket to a random value of the running process. Rejected: a file that has arrived and waits for a busy store would lose its authority when the process changes, and another server on the vault, which resumes waiting files, would delete it.

### D2. The local HTTP server names its own address

Such a server has no base URL by definition. The endpoint is `http://127.0.0.1:<port>/upload`, or `http://[::1]:<port>/upload` when it is bound there, from the address that it listens on. `upload_endpoint` accepts literal loopback HTTP already. A file that waits for a busy store is kept and retried, also after a restart, as on every HTTP server.

### D3. The stdio server listens while an upload is open

The first upload starts a listener in the serving process, on `127.0.0.1` and a port that the system picks. An upload is open until its ticket is used or has ended, its send has its answer, its session for parts has settled, and the time in which its page may read the outcome is over. When none is open, the port is closed. Without an upload, a stdio server opens no port.

The listener binds its socket itself and serves it on its own thread with its own event loop, as the health listener of a Cloud cell does. So it neither waits for the loop that answers the tools nor slows it. It writes nothing to standard output, which carries the protocol, and installs no signal handler.

**It starts from an empty context.** A server started inside a tool call would pass that call's context on to every request, and then any program that connects would look like the proven stdio client. A test sends a request to the listener and asserts that `is_stdio_request` is false in it.

It serves `POST /upload` and the routes of a session for parts. Part 3 adds the page and its status read. Every other path gets 404, so neither `/mcp`, `/api` nor the form at `GET /upload` exists there. Before a route runs, the request must have:

- a `Host` of exactly `127.0.0.1:<port>`, so a page that points its own name at this address is refused;
- no `Origin`, as from a shell, or exactly `http://127.0.0.1:<port>`, as from the upload's own page;
- a ticket, a session secret or a page token that this process issued. The page itself needs none: it is the same bytes for every upload. The general upload key is refused.

At most eight connections are open at a time. A body that is not complete ends after 60 seconds without a byte. A complete one may wait for its save.

### D4. Over stdio, a file is saved or refused, never kept for later

A stdio server can end with its client at any moment, and nobody would retry a waiting file. So its send answers only when the file is saved or refused. When the store stays busy, the answer says that the file is not saved and to send it again, the bytes are deleted, and the ticket stays usable. The promise to keep trying, which HTTP servers give, never appears there.

For the same reason a server that cannot commit refuses the save before it issues a ticket. Today a call that only issues a ticket skips that check, so a stdio server beside the service that holds the vault would take the bytes and only then refuse.

### D5. When the send cannot connect

Some clients run shell commands in a sandbox that refuses this computer's own address. The block then ends with exit 3. For a loopback address the text says: the shell may be in a sandbox; where the client lets the person allow a command outside it, ask that way, once; else the file is not kept, so say it and save what can be read of it. With part 3, the page link comes before "not kept", because the person's browser is not in the sandbox. A send that the person refused leads to no link, as `take-a-file-by-link` rules.

The ticket stays usable after a send that never arrived. When the page does not open either, the server runs in a container or on another machine, and the file is not kept.

### D6. What stays exposed

- **Another program** can connect to the port. Without a token of 256 random bits it gets the static page or a refusal. With one, it can add the one file that the token is for, and read nothing.
- **Another user of a shared computer** can, on some systems, read the ticket in the list of running commands while the send runs. This holds for every upload from a shell today. The worst outcome is a wrong file in place of the right one, and the answer names the size and digest of what arrived.
- **A port that was closed can be taken by another program.** A send that is started after that would hand it the file. The address is used for minutes, only the sender knows it, and a program of the same user can read the file already. Accepted, and named in the document on local installs.

### D7. How long

A ticket keeps its 15 minutes and a page link its 60, and the port is open no longer than the process. When the person closes the client, its stdio server ends, and the browser then says that it cannot open the address.

## Alternatives

- **The server opens the path itself.** A stdio server runs as the same user, so this needs no port and no ticket. Rejected: the client's own permission check on reading files would be bypassed. An instruction hidden in a web page could then make the assistant name a private key as the file to keep. The rule that the service receives bytes and no path stays.
- **A copy line and a second call** (the earlier draft): a shell command puts the file into a folder, and a second call saves it. It opens no port, and it works in a sandbox that blocks the address but lets the shell write to the temporary folder. Rejected as the one way, because a model can forget the second call, and it leaves out clients without a shell, native Windows and files above one request. If task 1.2 shows that the usual shells of two target clients block the address and offer the person no way to allow it, this comes back as the way for those clients.
- **A listener for as long as the server runs.** Simpler. Rejected: every stdio server of every client would hold an open port that is almost never used.
- **A Unix socket.** No other user could reach it. Rejected: a browser cannot open one, and the upload block would need a second form.

## Order and undo

Part 1, then part 2, then part 3 once `take-a-file-by-link` serves its personal page. Until part 3, a client without a shell gets today's refusal, which says how the person can keep the file. Undo of each part is a revert. No stored data changes form, and an open ticket ends within its time.

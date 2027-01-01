# Design

## Context

An upload ticket is a bearer secret for one file. The ticket's record holds the principal that asked for it and a digest, `binding`, made from the login's `client_binding` and `origin_session`. A claim recomputes the digest and asks whether the login still stands. The owner of a local install has neither field, so `prepare_upload` refuses.

Two local installs exist. A loopback HTTP server without a sign-in takes the service key as its bearer and already refuses a foreign `Host` and `Origin`. A stdio server has no address at all: the open pipe is the proof that the client is the one that started it.

A store-mode vault takes a commit only in the process that runs its store. So the bytes must arrive in that process.

## Decisions

### D1. An upload without a login is bound to the running process

At its start a server makes a random value and keeps it in memory. For a proven local owner, `principal_binding` returns `local-process:` and the SHA-256 of that value, the surface and the issuer family. The ticket, the held file and the page link use it where they use a login's binding today.

- The claim compares the digest as today. In another process, or after a restart, it differs, and the ticket is refused as one that has ended.
- Where the claim asks whether the login still stands, the answer for this binding is yes, because the process that holds the value is running. The same answer covers a file in parts, which asks for the owner's own login.
- A local owner is proven in one of two ways: `governance.authorization_transport.is_stdio_request` holds for the request, or the server runs as the loopback HTTP server without a sign-in and the request carried its service key. The label `mcp-local-stdio` alone proves neither, because it stands for both. A call with an authorization session, a REST call, a library call and the command line are no such owner and keep today's refusal.

Alternative: give a local install a login of its own. Rejected: it adds a credential to store, renew and explain, for a caller that the pipe or the key has proven already.

### D2. The local HTTP server names its own address

Such a server has no base URL by definition. The endpoint is `http://127.0.0.1:<port>/upload`, or `http://[::1]:<port>/upload` when it is bound there, from the address that it listens on. `upload_endpoint` accepts literal loopback HTTP already. Nothing else changes for this server, so this part is released first.

### D3. The stdio server listens while an upload is open

The first upload starts a listener in the serving process, on `127.0.0.1` and a port that the system picks. It stops when no ticket and no page link is open and no send runs. The next upload starts a new one. Without an upload, a stdio server opens no port.

The listener serves these routes of `server_transfer.py` and answers 404 to every other path: `POST /upload`, `/upload/sessions` with its parts, `GET /upload/send` and, once `take-a-file-by-link` brings it, `GET /upload/send/status`. It serves neither `/mcp` nor `/api`, and not the form at `GET /upload`, which takes the general upload key.

Each request is checked before its route runs:

- `Host` is exactly `127.0.0.1:<port>`. So a page that points its own name at this address is refused.
- `Origin` is absent, as from a shell, or exactly `http://127.0.0.1:<port>`, as from the upload's own page.
- Apart from the page itself, which is the same bytes for every ticket, the request carries a ticket or a page token. The general upload key is refused here.

The listener writes nothing to standard output, which carries the protocol, and installs no signal handler. It takes at most eight connections at a time, and ends one that brings no byte for 60 seconds. When it cannot start, the save call is refused with the reason, and no ticket is issued.

Alternatives:

- **A copy line and a second call** (the earlier draft). It opens no port. Rejected: a model can forget the second call, and it leaves out clients without a shell, native Windows and files above one request.
- **A listener for as long as the server runs.** Simpler. Rejected: every stdio server of every client would hold an open port that is almost never used.
- **A Unix socket.** No other user of the computer could reach it. Rejected: a browser cannot open one, and the upload block would need a second form.

### D4. What another program on the computer can do

It can connect to the port. Without the ticket or the page token, each of 256 random bits, it gets the static page or a refusal. With a token, which stands in the conversation and in the sender's environment, it can add the one file that the token is for, and read nothing. This is the same exposure that a loopback HTTP server has today, for a shorter time.

### D5. When the send cannot connect

Some clients run shell commands in a sandbox that refuses this computer's own address. The reply therefore holds both ways in order: the send step, and the page link for the person's browser, which the sandbox does not cover. The upload stays open when a send never arrives, so the link works after a failed send.

- The client asked the person about the command and the person said no: the send was refused. The assistant offers no link by itself, as `take-a-file-by-link` rules.
- The command ran and could not connect: the assistant gives the person the link.
- The link does not open either: the server runs in a container or on another machine. The assistant says that the file is not kept, and saves what it can read of it.

The upload block already tells a failed connection from a server's answer. The reply's step names what to do for each.

### D6. How long

A ticket keeps its 15 minutes and a page link its 60, and neither outlives the process. A person who closes the client ends its stdio server. The page then shows its sentence that it cannot reach Evermatter.

## Risks

- **A security program warns about a listening port.** The address is loopback and the port is open for minutes, so the usual firewall prompts do not appear. Task 3.3 checks it on macOS and Windows where a machine is available, and else names it as not checked.
- **Two stdio servers on one vault.** Each binds its uploads to itself. A server that cannot commit refuses the save before it issues a ticket, as it refuses every other save.
- **The event loop is shared.** A large body is read in the same loop that answers tools. The routes stream to disk in chunks as they do in the HTTP server.

## Order and undo

1. The binding and the local HTTP server (D1, D2), on its own.
2. The stdio listener (D3 to D6), on top of the server half of `take-a-file-by-link`. If that half is not on main when this is ready, the listener ships with the page that exists today and takes the link with it later.

Undo of either part is a revert. No stored data changes form, and a ticket from before the revert ends with its process.

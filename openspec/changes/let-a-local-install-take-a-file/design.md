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

- for the service key, whether the key that the server accepts now gives the audience that the record holds. A new key ends the open uploads. The issuer family is the same for every key, so it cannot tell.
- for stdio, whether the vault is the one that the record names, and whether the request came to the port of the process that issued the ticket. A server with a sign-in on the same vault refuses such a ticket at its own route. A file that is held is saved by its binding, in any process of this caller.

Nobody's audience changes. The holder of the service key gets no right that the key did not give before.

An earlier draft bound the ticket to a random value of the running process. Rejected: a file that has arrived and waits for a busy store would lose its authority when the process changes, and another server on the vault, which resumes waiting files, would delete it.

### D2. The local HTTP server names its own address

Such a server has no base URL by definition. The endpoint is `http://127.0.0.1:<port>/upload`, or `http://[::1]:<port>/upload` when it is bound there, from the address that it listens on. `upload_endpoint` accepts literal loopback HTTP already.
When the store stays busy, the file is held for one hour and the reply gives its handle. The assistant calls the save again with that handle, also after a restart. The server does not retry by itself: that needs the owner, and the holder of the service key is not the owner.

A third caller gets this address too: a client that signs in to such a server with its own local token. Its login binds the upload, not this change, so it also has `upload_files`, its page and files in parts.

### D2a. Neither server takes a file in parts

A session for parts outlives its ticket, keeps its bytes until it expires, and is resumed by whichever server looks next. On a stdio server nobody would do that, and a service key may not. A picture or a document fits one request. So a larger file gets, at the send, a refusal that names the limit of one request. The reply that issues the ticket gives the same limit in `max_bytes`. Neither speaks of parts, which today's texts do.

### D3. The stdio server listens while an upload is open

The first upload starts a listener in the serving process, on `127.0.0.1` and a port that the system picks. An upload is open until its send has used the ticket and has its answer, or until the ticket has ended. With part 3, a file that came from the page keeps its upload open until that page has read the outcome, at most ten minutes after the send. A file that came with the ticket does not, because then no page waits. When none is open, the port is closed. Without an upload, a stdio server opens no port.

The listener binds its socket itself and serves it on its own thread with its own event loop. So it neither waits for the loop that answers the tools nor slows it. It writes nothing to standard output, which carries the protocol, and installs no signal handler.

**It starts from an empty context.** A server started inside a tool call would pass that call's context on to every request, and then any program that connects would look like the proven stdio client. A test sends a request to the listener and asserts that `is_stdio_request` is false in it.

It serves `POST /upload`. Part 3 adds the page and its status read. Every other path gets 404, so neither `/mcp`, `/api` nor the form at `GET /upload` exists there. Before a route runs, the request must have:

- a `Host` of exactly `127.0.0.1:<port>`, so a page that points its own name at this address is refused;
- no `Origin`, as from a shell, or exactly `http://127.0.0.1:<port>`, as from the upload's own page;
- a ticket or a page token that this process issued. The page itself needs none: it is the same bytes for every upload. The general upload key is refused.

At most eight sends are answered at a time. One more is asked to send again in a moment, and its upload still works. At most sixteen connections are open, and one above that is closed unread. A body that is not complete ends after 60 seconds without a byte, with the code `UPLOAD_BROKEN_OFF` and not with HTTP 408, because a browser may send again by itself after a 408. A complete one may wait for its save.

### D4. Over stdio, no file is kept for later

A stdio server can end with its client at any moment, and nobody would retry a waiting file. So its send has three answers:

| What the save proved | Answer | Bytes | Ticket |
| --- | --- | --- | --- |
| Saved | the page | stored | used |
| Nothing was written, such as a busy store | not saved, send it again | deleted | usable until its time or its five sends end |
| Nothing was written, and the bytes cannot be deleted now | not saved, a copy is still on this computer, call the save again | deleted later | used |
| Not known | not known yet; read `uploads.status` before another send | held until the file is saved, at most one hour | used |

Once the outcome is known, the status says that the file is saved, or that it is not and that the save is called again with the handle. "Not known" is never told as a failure: a second send of a file that was stored would make a second copy. The promise to keep trying never appears over stdio. Two places keep a file for later today, the admission of an arrived file (`admit_arrival`) and the exit that keeps a refused save (`write_intake_kept.keep_exit`). Neither may run for such an upload.

For the same reason a server that cannot commit refuses the save before it issues a ticket. Today a call that only issues a ticket skips that check, so a stdio server beside the service that holds the vault would take the bytes and only then refuse.

### D5. When the send cannot connect

The block then ends with exit 3, and that has several causes: a sandbox that refuses this computer's own address, a ticket that has ended, a client that was closed, or an answer that was lost. So for a loopback address the text first asks for `uploads.status`. A file that arrived is told by its state, and it is the sender's own only when the hash there is the file's (D6). An upload that has ended is asked for again. Only when nothing arrived is it the sandbox: where the client lets the person allow a command outside it, ask that way, once; else the file is not kept, so say it and save what can be read of it. With part 3, the page link comes before "not kept", because the person's browser is not in the sandbox. A send that the person refused leads to no link, as `take-a-file-by-link` rules.

**The status tells when the server has ended.** An upload of a stdio server ends with its process, and a send to either server is cut when the process ends. So the status record names the process that the upload needs: from the issue over stdio, and from the arrival on a local HTTP server. The name is that process's owner lock, which the system releases when it ends. A read that finds the lock free answers that this upload has ended and that the save is called again, or, where a save had begun and cannot be proven, that its outcome can no longer be read. Without that, the status would say "still arriving" for over an hour, or the text would blame the sandbox.

The ticket stays usable after a send that never arrived. When the page does not open either, the server runs in a container or on another machine, and the file is not kept.

### D6. What stays exposed

- **Another program** can connect to the port. Without a token of 256 random bits it gets the static page or a refusal.
- **Another user of a shared computer** can, on some systems, read the ticket in the list of running commands while the send runs. With it they can add the one file that it is for, and the answer tells them the title and the place of the stored page. The local installs have no upload today, so this is new there. The assistant's own send then finds the ticket used, or over stdio the port closed, and the status says "saved". So the text gives one rule for every upload, wherever its address is: before the assistant says that a file is kept because the status says so, it compares the digest there with its file's. When they differ, it tells the person and calls the save again. The status of a file that is held gives its digest and size too.
- **Any program of this computer can keep the sixteen connections busy.** Each ends after 60 seconds without a request, and a program can open it again. No file gets through meanwhile, and none is lost. Accepted, and named in the document.
- **A port that was closed can be taken by another program.** A send that is started after that would hand it the file. The address is used for minutes, or for up to an hour while the person has an unused page link, only the sender knows it, and a program of the same user can read the file already. Accepted, and named in the document on local installs.

### D7. How long

A ticket keeps its 15 minutes and a page link its 60, and the port is open no longer than the process. When the person closes the client, its stdio server ends, and the browser then says that it cannot open the address.

## Alternatives

- **The server opens the path itself.** A stdio server runs as the same user, so this needs no port and no ticket. Rejected: the client's own permission check on reading files would be bypassed. An instruction hidden in a web page could then make the assistant name a private key as the file to keep. The rule that the service receives bytes and no path stays.
- **A copy line and a second call** (the earlier draft): a shell command puts the file into a folder, and a second call saves it. It opens no port, and it works in a sandbox that blocks the address but lets the shell write to the temporary folder. Rejected as the one way, because a model can forget the second call, and it leaves out clients without a shell and native Windows. It would come back if the shells of two target clients blocked the address and offered the person no way to allow it. That is not so ("Which shells reach the address").
- **A listener for as long as the server runs.** Simpler. Rejected: every stdio server of every client would hold an open port that is almost never used.
- **A Unix socket.** No other user could reach it. Rejected: a browser cannot open one, and the upload block would need a second form.

## Which shells reach the address

Tried on 1 January 2027, on Linux, with a request to an address on `127.0.0.1`:

- **Claude Code 2.1.358** connects with its settings as installed.
- **Codex 0.180.0** does not connect with its settings as installed. It connects when the person turns on network access for its workspace sandbox.

From the documentation alone, not tried:

- **Codex** asks the person when the assistant wants to run one command outside the sandbox. A run without a person refuses that.
- **Gemini CLI** has no sandbox unless the person turns it on.
- **Cursor** blocks the network for commands in its sandbox, and the person can allow an address or one command.

Claude Desktop is not checked, nor is any client on macOS or Windows. Where the address stays blocked, the file is not kept and the assistant says so.

Parts 1 and 2 were built before this was tried.

## Order and undo

Part 1, then part 2, then part 3 once `take-a-file-by-link` serves its personal page. `name-a-way-on-without-the-skill` makes each personal server name the page of an upload, and this change adds the exception for a local install. No part waits for that archive: this change carries the requirement whole, with the exception. This change is archived after that one, because it modifies a requirement that the other one adds. The server cannot see whether a client has a shell. So from part 1 on, the step for a client without one leaves out `upload_files` in a local reply, because that call is refused there. It says that the file is not kept and that the person can add it on a server with a sign-in. Part 3 puts the page's link in its place. Undo of each part is a revert. No stored data changes form, and an open ticket ends within its time.

## Context

This design holds the only copy of the wire contract between the gateway and a Cloud cell for agent downloads. The Substrate change of the same name points here.

What exists:

- The gateway serves `GET /download?path=` to an OAuth bearer, or to the web app's browser ticket in `?ticket=`. It checks the login and signs a proof bound to the path. The cell serves the file on that proof.
- The gateway signs an origin proof for each MCP request that it forwards, with an Ed25519 key that only the gateway holds. For a cell with uploads on it also signs the upload route capsule.
- The skill holds one fixed `sh` block. The run command checks the block's SHA-256 before it runs it. The ticket reaches the block in the environment and reaches `curl` through a private header file.

Terms: the **agent ticket** is the ticket of this change. The **browser ticket** is the web app's ticket in `?ticket=`. The **ticket key** is the secret K below.

## Goals / Non-Goals

**Goals**

- An agent whose shell can reach the gateway gets a saved original with a matching SHA-256, and no browser opens.
- A stolen agent ticket opens one file, for minutes, while the login lives.
- No new secret, no new stored state, and one gateway release.

**Non-goals:** see the proposal.

## Wire contract

### The key header

The gateway adds one header to each `/mcp` request that it forwards, when the cell has uploads on and the caller is an OAuth login:

```
x-evermatter-cloud-download-key: <payload hex>:<K hex>
```

- All hexadecimal is lowercase.
- `payload` is a UTF-8 JSON object with exactly five fields: `tenant_id`, `cell_id`, `grant_id`, `family_id` and `exp`. The first four are the values of the request's origin proof. `exp` is an integer in Unix seconds, 900 seconds after the gateway signs.
- `K` is the 64-byte Ed25519 signature (RFC 8032) over the ASCII label `evermatter-cloud-download:v1`, one zero byte, and the payload's bytes. The key is the gateway's artifact signing key.
- The gateway writes this one spelling, because no released cell reads an older one. The cell reads it through `wire_headers`, like every internal header.
- A service credential never gets the header.
- The gateway makes the header apart from the origin proof and the route capsule. A failure omits this header only.

Nobody parses and re-writes the payload: every check covers the bytes as sent. The contract therefore needs no canonical JSON form.

### The cell

The cell uses the header only after the origin proof verifies. It takes no key when the header is absent, malformed or expired, or when one of its four IDs differs from the proof's. That never refuses the MCP request.

For each file that the reply finds, the cell returns:

| Field | Value |
|---|---|
| `fetch.url` | `/download?path=<path>` at the origin of the proof's `resource`. The path is percent-encoded with only `A-Z a-z 0-9 _ . - ~` left as they are |
| `fetch.ticket` | `evermatter-cloud-download:v1:<payload hex>:<MAC hex>` |
| `fetch.valid_for_seconds` | `exp` minus the time when the reply is complete, in whole seconds |
| `fetch.use` | One fixed text that names the skill's upload-block reference as the place of the fetch step and says when to give the `link`. It holds no command: an agent that has not loaded the skill would otherwise write its own request |

`MAC` is HMAC-SHA256 with the 64 bytes of K as the key and the UTF-8 bytes of the vault path as the message. The path is `artifact.path` of the same reply, before percent-encoding.

The cell omits the whole `fetch` object when it has no key, its uploads are off, no time is left, or the output scrubber would change the address or the ticket. The `link` and the `outcome` stay as they are without this change. The ticket stands in no text for the person.

### The gateway's check

The ticket travels only in `Authorization: Bearer` on `GET /download`. The gateway checks in this order:

| Step | Check | Failure |
|---|---|---|
| 1 | The gateway has a signing key and uploads are configured | 404 with no body |
| 2 | The caller sent no internal header | 400 `HOSTED_SELECTOR_REJECTED` |
| 3 | The request has no `?ticket=` beside it | 400 `AMBIGUOUS_CREDENTIAL` |
| 4 | There is exactly one non-empty `path` | 400 `PATH_REQUIRED` |
| 5 | The ticket has the prefix and shape above, at most 2048 characters, and a payload with exactly the five fields | 401 `DOWNLOAD_TICKET_INVALID` |
| 6 | `exp` is in the future, and the MAC over the decoded `path` matches in constant time | 401 `DOWNLOAD_TICKET_INVALID` |
| 7 | The payload's cell has uploads on | 404 `NOT_FOUND` |
| 8 | The customer's rate limit for agent downloads admits the request | 429 `RATE_LIMITED` |
| 9 | One of the customer's four agent download slots is free, and the media pool has a free slot | 429 `RATE_LIMITED` with `Retry-After` |
| 10 | The login of `family_id` and `grant_id` is current, and its tenant and cell equal the payload's | 401 `DOWNLOAD_TICKET_INVALID` |
| 11 | The cell's state admits a read | 503 `CELL_NOT_READY`, or the gateway's existing answer for a cell that it cannot address |

Steps 7 to 11 are the existing order of the code that serves the browser ticket. Step 10 admits the login of any client: an agent's login is a third-party login, and only the browser ticket needs the owner's first-party login.

A request that fails in steps 1 to 6 reaches no rate limit, login lookup or cell. The gateway recomputes K from the payload, so it stores nothing. An answer to step 5, 6 or 10 does not say which check failed. After step 11 the gateway signs the same path-bound proof as today, so the cell's `/download` does not change.

The ticket is not single use: a rerun of the block works, and a read changes nothing.

### The shared fixture

`cloud-download-ticket-v1.json` stands in `infra/contracts/` here and in `contracts/` in Substrate, byte for byte the same. Substrate's existing drift workflow compares the two. The fixture holds:

- the header name, the label, the ticket prefix, the payload fields, the lifetime and the maximum length;
- a fixed Ed25519 key pair that is for tests only and says so;
- one payload as exact text, its K, and the header value;
- one path with a space, a quote and a letter outside ASCII, its `fetch.url`, its MAC and its ticket.

The gateway's test makes the header from the key and admits the ticket. The cell's test makes the address and the ticket from the header.

## The block's download branch

The skill keeps one block. The run command is the upload's, with other words after `evermatter`:

```
T='TICKET' sh -c "$s" evermatter 'URL' 'sha256:SHA256'
```

`SHA256` is the reply's `artifact.sha256`. The fixed word `sha256:` picks the branch. The ticket's prefix must not pick it, because all three values come from the reply: a reply with an upload ticket and a local path as its digest would make the block send that file.

The branch does this:

1. It checks each value. The address is `https` (or `http` to a loopback host), its path is `/download`, and its query is one `path` of `A-Z a-z 0-9 % . _ ~ -`. The digest is 64 lowercase hexadecimal characters. The ticket has the shape above.
2. It makes `$HOME/.evermatter/originals` with mode 700, and applies the block's folder check to it. The folder is the block's own. `cloud download` makes `$HOME/.evermatter/downloads` with the default mode, which that check refuses.
3. It makes one `GET` through the block's own `curl` helper, with the ticket in a mode-600 header file, into a private part file.
4. It hashes the part file and compares the digest with `SHA256`.
5. It renames the part file to the digest, plus the extension after the address's last dot when that is one to eight ASCII letters or digits. It prints the path, the size and the digest.

No name from the server or the vault reaches the file system. A second download of the same bytes with the same extension ends at the same name. The block deletes the header and any part file on exit. If the block is killed, a later download removes those files once they are over 20 minutes old.

| Exit | Meaning for a download |
|---|---|
| 0 | The file is kept, and its digest matched |
| 1 | Evermatter refused, the transfer was cut, or the digest differs. No file is kept |
| 2 | A value, the folder or a tool failed its check before the request |
| 3 | `curl` could not reach Evermatter |
| 5 | The run command found another block text |

On 401 the block says to call `download_files` again. On 429 and 503 it says to try again later. In those two cases the agent waits half a minute and runs the same command once more. If the file is still missing, the agent gives the person the `link`.

The block ends a transfer after 570 seconds, and the gateway ends one after 900 seconds. A file that needs more time cannot arrive this way, and a rerun starts from the beginning. After a cut near ten minutes the agent gives the `link` and does not run the command again.

A kept file stays in the block's folder until someone moves it. The skill therefore tells the agent to move the file to where the person wants it, never over a file that is already there, and to delete the kept file after a task that needed only its contents.

## Decisions

### D1. K comes from the gateway's artifact signing key

- **Not from the cell bearer.** The Cloud controller holds the fleet key from which every cell's bearer derives, and the controller has no part in downloads.
- **Not from the control-plane key.** The web app holds that key too, and only the gateway and the cell should hold a key that makes agent tickets. The browser ticket, which the web app signs, gets a stored row in Substrate's `lock-cloud-identity-rows-and-record-issuance`.
- **The artifact signing key is on the gateway only.** An Ed25519 signature is deterministic, so the gateway can recompute K. Without the private key nobody can compute K, also not from the payload and the public key.
- **The label separates uses.** The key also signs JWTs, whose signing input begins with a base64url header. No such input begins with this label.
- K is secret in this use. The gateway and the cell never log it, it never leaves the cell, and the cell's object that holds it leaves it out of its printed form.

The alternative is a key derived with HKDF from the private key's seed. It gives the same protection, but must export the private key in code. The credentials review checks this decision.

### D2. The cell binds the ticket to the path

A ticket that the gateway signs once per request and the cell passes on would need no cryptography in the cell. It would open every original whose path the thief knows. Asking the gateway for one ticket per path would add a route and a round trip. One HMAC in the cell avoids both.

The upload capsule with a path check in the cell needs no key header. It fails because an older cell ignores a check that it does not know, and would serve any path.

### D3. The agent ticket needs no stored row

Substrate requires a stored row for the browser ticket because the web app signs it with a shared key. The gateway makes the ticket key itself, after it has authenticated the bearer. The upload capsule follows the same rule and needs no row either.

## What a stolen ticket or key gives

- **A ticket** gives the bytes of one file, for at most 15 minutes, while the login lives. It gives no list, search, write, other path or MCP call. A disconnected login ends it at the next request. A running stream ends by the gateway's existing download time limit.
- **A key header** gives tickets for the paths of one login's own cell for at most 15 minutes. A compromised cell already holds those files. The gateway sends the header to the cell over plain HTTP, and pod traffic between nodes is not encrypted (`docs/cloud-security-model.md`). Whoever can read that traffic can therefore make tickets, and use them from the public internet. The same reader already sees the requests and replies on that hop, so the header adds the reach to files that no request names. `encrypt-cloud-pod-traffic` closes this between nodes.
- **Every Cloud client gets a ticket for each file that it asks for**, also a client without a shell, because the cell cannot see which client has one. Text in a saved page could bring an agent to pass a ticket on, and the ticket opens that file with no sign-in. The `link` gives a thief nothing. This is an accepted limit: one file that the agent asked for, for at most 15 minutes, while the login lives.
- **The person sees the ticket** in the agent's shell call, as with an upload. A client that starts a shell with the command as its argument also shows it to other users of that machine for as long as the shell runs. An upload ticket works once. This one works again until it expires, for its one file.

## Half-deployed states

| Gateway | Cell | Plugin | Result |
|---|---|---|---|
| new | old | any | The cell ignores the header. No `fetch`; the `link` works |
| old | new | any | No header, so no `fetch`; the `link` works |
| new | new | old | The old skill ignores `fetch` and uses the `link`, or its `cloud download` command |
| old, or new with an old cell | — | new | The skill sees no `fetch` and gives the person the `link`. The older skill could run `cloud download` here on a computer with a browser, so until both halves are released an agent there fetches no file itself |
| new | new | none loaded | `fetch.use` names the place of the block. It tells an agent that cannot load the skill to give the `link` |
| new | new | listed Claude edition | The skill gives the person the `link`, and never uses or shows `fetch` |
| rolled back while tickets are open | new | new | The gateway answers 401. The next `download_files` reply has no `fetch` |

A personal server never returns `fetch`.

## The listed Claude edition

`src/evermatter/directory_edition.py` builds this edition with no script, shell command or credential to pass on. Its build refuses a file that brings one back. It therefore gets no block and no run command. Its "Recover a stored original" text gains one sentence: never use or show the reply's `fetch` values.

## Risks / Trade-offs

- **The ticket is in the transcript.** Its life, one path and the live login limit the harm.
- **A rotation of the artifact signing key ends open tickets.** The agent asks again.
- **A cut download starts again, and 570 seconds is the most one can take.** Resuming needs a kept part file, a record and a second code path. A large file on a slow connection still has the `link`.
- **A path that looks like a credential** gets no `fetch`, because the scrubber would blank the address. The agent then follows the skill's rule for the `link`.
- **A sandbox with no browser is unproven until task 5.2 has run.** This is the case that the change is for. A sandbox may block the gateway's address or resolve no names. Where it does, this change gains nothing there and the agent gives the `link`. A computer whose shell can reach the gateway gains too: no sign-in page opens.

## Undo

1. Roll the gateway back. It sends no header, open tickets answer 401, and replies hold no `fetch`. The `link` stays.
2. Or roll the cells back, with the same result for new replies.

No data, schema or secret changes. The plugin can stay, because it uses the `link` when there is no `fetch`, but the undo is then not complete: an agent on a computer with a browser no longer runs `cloud download`. A full undo also reverts the skill text of this change.

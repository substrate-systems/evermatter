## Context

A ticket is a bearer secret for one upload. It fixes the login, the lane, the destination or the save call, the size limit and, when the assistant gave one, the digest. The sender in a shell reads the send's answer, which names the page and the `cite` that the assistant writes next. The personal page reads the same answer and shows the stored path and the hash.

On Cloud a request reaches the gateway first. The gateway learns the cell and the login from a signed route capsule inside the ticket. The capsule lasts 900 seconds, and both halves refuse a longer one. It is signed and not encrypted, so its holder can read the ids in it.

Two halves are built from this contract: the server (this repository) and the gateway with its page (Substrate). Both halves test against `infra/contracts/upload-page-v1.json`, which holds the token's form, the tables of D4 and every sentence that a page shows.

## Decisions

### D1. Which upload has a link

A link belongs to an upload that is saved as the file arrives:

- `save_source` and `save_evidence` with `upload`;
- an Evidence upload with a destination (`upload_files`), and each file of such a batch, as today.

The file of a person's phone has no path that the assistant knows. So `upload.path` becomes optional: `"upload": {}` opens the upload for a file that only the person can reach. Its reply holds the link and the `status` step, and no send step, because there is no path to send from. Where the cell can give no link, because its gateway sends no pass or has no upload route for this cell, the call opens nothing. Its answer then gives the Home link, so no upload waits that nothing can send. The texts about sending name a link by the same two conditions.

An upload whose file only waits for a later call has no link: after the person's send the assistant would have to find and name the file. A file in parts has none either. For several files to one save the assistant makes one call for each.

### D2. The link

`<origin>/upload/send#evermatter-upload-page:<secret>` on a personal server.

`<origin>/upload/send#evermatter-upload-page:<pass>.<secret>` on Cloud.

The origin is the origin of the upload's `endpoint`. The page, `POST /upload` and the status read are on that one origin. The fragment reaches no request and no server log.

The secret is 64 hexadecimal digits, made by the cell. The server stores only its digest. The pass is made by the gateway. It is opaque to the cell and to the page, has at most 320 lowercase letters and digits, and is encrypted, so its holder reads no id in it. The gateway finds the cell, the login and an end time in it. What is inside is the gateway's choice. A pass lasts at least 140 minutes from the request that carried it: 60 in which the link takes a file, 60 for the longest send, 15 for the reads after it, and a margin. Only the cell judges when the link stops taking a file.

The gateway sends a fresh pass with each request to a cell, in the header `Evermatter-Upload-Page`, and removes that header from what a client sends. The cell copies the pass into the link. Without the header the cell gives no link and keeps the Home link of today, so either half can be released first. The route capsule does not change, and an older cell ignores the header.

Alternatives:

- **The route capsule in the link.** Rejected: it shows ids, is long, and ends after 15 minutes. A longer capsule would make an older cell refuse the whole request.
- **A short id that the gateway stores.** The shortest link. Rejected for now: the gateway would write a row for each request, or need a way for a cell to register an id in the middle of a reply. The pass can be replaced by such an id later without a change to the cell.
- **A page behind the sign-in to Evermatter Cloud**, with a link that holds no secret. It needs no pass. Rejected as the only way: a browser inside a chat app on a phone shares no sign-in with the phone's own browser, so the person would sign in by mail in the middle of a send. A personal server has no such sign-in at all.

### D3. A secret of its own, for the same upload

A claim with the page secret or with the ticket spends the one upload, so a file is taken once, whichever way it comes.

The reason for a second secret is what an answer shows. The sender's answer names the stored page, and says "Already saved" when the bytes were there before. A person who passes a link on, or a chat that is shared, would pass on a way to ask whether a given file is in the memory. An answer to a page token holds only the fields of D4, and it does not tell a new file from an earlier copy.

Alternative: one secret, and a form field that asks for the short answer. Rejected, because the holder of the link chooses the field.

Today the claim deletes the ticket's record. The page's record therefore stands with the upload's status record: the digest of the page secret, the login that opened the upload, the end of the send and the end of the read. The upload's own record, with its lane, save call, limit and number of sends, lives until the later of the ticket's and the link's end. The ticket's 15 minutes is a field in it. Today that record is refused, and removed by the next upload, as soon as the ticket ends. Every upload with a link gets a status name, also a Cloud upload with a destination, which has none today.

### D4. What an answer says

Each answer to a page token is JSON with `state`, `text` and `again` (whether this link takes another send). `max_bytes` is the most that the link takes. It is in each answer after which the page can show the form: `ready`, `too_large`, and `not_saved` with `again` true. So the page refuses a larger file without sending it. The page shows `text` as plain text.

| `state` | HTTP | `again` | `text` |
|---|---|---|---|
| `ready` | 200 | true | Pick the file. This link takes one file, up to {limit}. |
| `arriving` | 200 | false | The file is on its way. Keep this page open. |
| `saving` | 200 | false | The file has arrived and is being saved. |
| `saved` | 201 on the send, 200 on a read | false | Saved. You can close this page. |
| `not_saved` | the refusal's own | true | Not saved: {reason}. You can try again here. |
| `not_saved` | the refusal's own | false | Not saved: {reason}. Ask the assistant for a new link. |
| `held` | 202 | false | The file arrived, but it is not saved yet. Tell the assistant. |
| `unknown` | 202 | false | Whether it was saved is not known yet. This page looks again by itself. |
| `used` | 409 | false | This link has been used. Ask the assistant whether the file was saved. |
| `ended` | 410 | false | This link has ended. If you already sent the file, ask the assistant whether it was saved. |
| `too_large` | 413 | true | Not saved: the file is larger than {limit}. Ask the assistant how to add a larger file. |
| `busy` | 503 with `Retry-After` | true | Not saved: Evermatter cannot save right now. Try again here in a minute. |

`{limit}` is a whole number, rounded down: of MB from 1,000,000 bytes, of KB from 1,000 bytes, and of bytes below that, with a comma between thousands. The contract file holds the rule and examples, so both halves write one limit alike.

`used` and `busy` are answers to a send only. A read of a used link gives the state of its file instead. A read that cannot be answered now gives `unknown`, on both halves, so a page never denies a file that it asks about. A read answers with HTTP 200, and `ended` with 410. An `unknown` that found nothing out, because the server cannot look now, comes with 503. The page takes that one as no answer (D5). An `unknown` with 200 speaks of a file that was sent, maybe from another tab. Everything else the page and the gateway judge by `state`, not by the HTTP code.

A send that broke off answers 400, never 408. A browser may send a request again by itself after a 408, and that second send would count.

Each stored state of an upload has one row:

| Stored | Answer to a read |
|---|---|
| nothing received | `ready` |
| nothing received, and the last send was refused | `not_saved`, `again` true |
| arriving: claimed, and the last byte has not come | `arriving` |
| claimed, and every byte has come | `saving` |
| saved | `saved` |
| refused or failed for good | `not_saved`, `again` false |
| held, waiting for a retry, or kept for a later save | `held` |
| unknown, a record that cannot be read now, or `arriving` for longer than a send may take | `unknown` |
| past the end of the read, not found, malformed | `ended` |

Today `arriving` covers the whole time until the save settles. The server adds the step to `saving` when the last byte is stored.

`{reason}` comes from a closed list by the refusal's code:

| Cause | `{reason}` |
|---|---|
| the connection broke while the file was sent | the file did not arrive completely |
| the ticket's digest differs | this is not the file that the assistant asked for |
| an empty file | the file is empty |
| no room for the file now | there is no room for it right now |
| every other refusal | Evermatter did not take this file |

No refusal text of today is passed on. Some of them name a tool, the number of files that a login holds, or a stored page. A broken connection is recorded as `TOO_LARGE` today. It gets a code of its own, and the upload stays usable. Both halves end a send that brings no byte for 60 seconds, so a phone that lost its network does not hold the upload. Both halves also end a send after 60 minutes in all, which the cell counts from the claim. A sender that brings a byte now and then does not hold the upload longer. Such an end is the same as a broken connection: nothing is kept.

**The gateway's own answers** use the same form:

- A pass that it cannot open, or that has ended, or whose login has ended before the send: `ended`.
- On a send whose declared size is above the gateway's own limit: `too_large`, with `gateway_max_bytes` of the contract file.
- On a send, too many requests, or a cell that does not answer, before a byte was relayed: `busy`.
- On a read, the same: `unknown`.
- Once bytes were relayed: what the cell says, also when the login ended meanwhile. Without a readable answer from the cell: `unknown`. Never `ended`, `busy` or `not_saved`.

### D5. A status read for the page

`GET /upload/send/status` with the page token answers from the same tables. It changes nothing and spends nothing. It works for 75 minutes after the link stops taking a file: a send that begins in the link's last minute may run for an hour, and its result can still be read for 15 minutes.

After a lost answer, and after every answer `unknown`, the page reads the status after 2, 5, 10, 20 and 40 seconds, and then each minute while the state is `arriving`, for as long as one send may take: 60 minutes. The contract file holds that number, and the cell ends an old `arriving` by it. When the state is still `saving` or `unknown` after that, it shows the contract file's sentence "Whether it was saved is not known yet. Ask the assistant to check."

Before this tab has sent a file, nothing waits for an end. A read without an answer then shows "Evermatter can't be reached right now. This page tries again by itself." The page reads again at the same times, and after them once a minute without an end. The form comes when a read says `ready`.

### D6. A second send

The link keeps at most one file. A send that kept nothing leaves it usable, up to five sends, as the ticket does today. A send while another one runs takes no byte, and answers with the state of the first. A send after the file was kept answers `used`.

The person can want a link to stop, for example when it went to the wrong chat. `cancel_uploads` therefore takes the status name of an upload that has no whole file. It ends the link and the ticket together, and its answer says that the upload was ended before a file arrived. The page then answers `ended`. Only the login that opened the upload can end it. While a file is arriving the call ends nothing and asks for a new look shortly. A saved file is not taken back.

An upload in parts that was given up would read as arriving until 24 hours after its last part. The same call therefore ends it, while no part is being written, and frees its place. A part that is being written, and an upload whose bytes have all come, answer busy. So does an upload that a send has just claimed: its ticket is gone while its status still says that nothing came, which needs no state of its own.

### D7. What the page sends

`POST /upload` with `Authorization: Bearer <page token>` and a multipart form: `filename`, then `file`. The page token takes no other field: lane, hold, destination, save call and digest come from the stored upload. The gateway opens the pass and calls the cell's own route:

| | Send | Status read |
|---|---|---|
| Cell route | `POST /upload` | `GET /upload/send/status` |
| Token | `evermatter-upload-page:<secret>` in the header that carries a ticket today | the same |
| Proof's `purpose` | `upload`, as today | `upload-page-status`, new |
| Proof's own field | `ticket_sha256`, the digest of that token | the same |

The cell takes a status read only with the new purpose, and a send only with `upload`. So no proof that travels on a read can spend an upload.

The person may pick a file with another name or type than the assistant expected, such as a photo in another format. The stored original keeps the picked file's name and its real type. The title, kind, reason and destination stay the assistant's. Characters of the name that do not print are dropped, such as the sign that turns the writing direction, because they can hide the real type. A name that is too long for the disk is cut, and keeps its extension; the outcome says that the name was shortened. When the assistant gave no title, the outcome of the status read says only that the file came by the link. The step that follows a picture points to the page of the answer, also under a title, because an Evidence page carries the file's own name. The name then stands in the receipt alone: a stranger with the link could write a sentence in it. Today an upload bound to a save refuses another file name. That check stays for the ticket in the reply and does not apply to a page token.

### D8. The page on a phone

A phone can unload the page while the camera or the file list is open. The page takes the token out of the address at once, as today. It keeps the token in the tab's session storage while the link takes a file or the answer may still change, and removes it at every other end, also at a `not_saved` that takes no other send. A new token in the address replaces the stored one, also when only the part after `#` changes and the browser does not load the page again. The page then forgets the chosen file and starts again, so a file that was picked for one link never goes to another. Without storage the page works until it is reloaded, and then says that the link must be opened again from the chat.

Some chat apps open a link in a browser of their own, where the file list may not open. The page has a "Copy link" button, and a sentence that says to open the link in the phone's browser when no file can be picked.

The page shows the picked file's name before the send. It names the limit, and it refuses a larger file without sending it.

Both pages send `Cross-Origin-Opener-Policy: same-origin`, so a page that opened this one holds no reference to its window. The contract file holds the rules and the headers that both pages keep.

### D9. How long, and how many

A link takes a file for 60 minutes, and never longer than the login. The ticket of a shell keeps its 15 minutes. Fifteen minutes is short for a person who must fetch a phone. In the upload's status, `expired` and the remaining time mean the later of the two ends.

A login may hold 16 open tickets. An upload counts there for its first 15 minutes, also one without a path. After that it counts as an open link while it has received nothing. When a login has 16 such links, the next one ends the oldest, so a link that nobody opened blocks no upload.

A send by a link may run for 60 minutes, as long as the link itself lives. Fifteen minutes would end a full-size file from a slow phone each time, and the page would ask the person to try again. A send that brings no byte for 60 seconds still ends, so a phone that went away holds nothing for long.

The longer time opens no new way to hold sends. A link takes one send at a time, so whoever holds one link holds one send. The server counts no running sends for a login, neither with 15 minutes nor with 60: the 16 places count uploads that have not begun. A login could already hold as many sends open as it opens tickets, and the send of a ticket has no end of its own, only the 60 silent seconds. The send of a link stays the shorter one of the two. A send holds a connection and the space of the bytes that came, and the disk floor refuses more bytes before the disk is full.

### D10. What the assistant does

The order in the reply stays: a file that the app holds goes in `files`; a shell with the skill sends the file; else the person gets the link. ChatGPT holds its attachments as handles, so the step says first that an attachment in this chat goes in `files` and needs no link.

A link that the assistant only offers keeps nothing. So a reply that has a link holds it, and its step asks the assistant to give it to the person in the same answer. A reply without one names the single call that returns it, for the same lane: `save_source` or `save_evidence` with an empty `upload`. A shell that finds no connection to Evermatter is the same case: the skill then points to the link that the reply already holds.

The edition of the plugin that Claude's directory lists has no uploader and runs no command. So it goes the same way: an empty `upload`, the link to the person, and Home where the reply has no link. It never passes a path and never calls `upload_files`.

After the send the assistant reads `uploads.status`, which keeps its full receipt and says that the file came by the link. For a picture, the read carries the same `meaning` step that the sender's answer has.

A send that the client or the person refused stays refused. The assistant offers no link for it by itself. It says at most that the person can add the file, and how.

## Risks

- A link is a bearer secret. Who holds it can add one file to the memory and read nothing of it. It works once, for an hour at most, and ends with the login.
- A stranger with the link can use it up, or save a wrong file under the assistant's title. The assistant sees the saved file's name in the receipt of the status read, and the person can remove the file. `cancel_uploads` ends a link that got no file.
- Somebody can pass on a link of their own to collect a document from a stranger. The page therefore says, above the file picker, whose memory gets the file. It names nobody, because an answer to a page token shows nothing of the memory.
- A model can copy a long link wrongly. The page then says that the link has ended. The pass is limited to 320 characters for this reason, and the outcome check counts such links.
- Whether the browser inside each chat app opens the camera and the file list is not tested yet. The "Copy link" button is the way out.
- A file above the size of one request has no way by link. The page names the limit, and the assistant names what takes a larger file. On Cloud that is the person's Home page, which files a file of any size that the server has room for, so no text gives a number for it. There the assistant's title, kind and reason are lost. On a personal server only an app with a shell and the skill sends such a file, so the goal is not reached there.
- After a rollback to a release without the link, the older server reads only the end of the whole record, so a ticket that is still open then lives 60 minutes instead of 15.
- After the same rollback the older server shows the login that owns an upload the private fields that are new here, in the answer to a status call: a digest that names the login, when the send began, whether every byte has come, and whether the agent gave a title. None of them is a secret, and no other login sees them. The older server also knows only the access token that asked for the upload, so after a renewal the login no longer reaches the files that wait there. They end after their hour, and the person sends them again.

## Rollout

1. The server: page secret, answers, status read, the personal page. On a personal server this is live with the release.
2. The chart's routes for `GET /upload/send` and `GET /upload/send/status`. They are live before the gateway sends its first pass. Without them the edge answers 404, and a person would hold a link that opens nothing. Until the gateway has its page, it answers these paths with 404 itself.
3. The gateway and its page, with the pass switched on for a canary cell. The chart value `cloudGateway.uploadPagePass` names the cells, is `off` by default, and asks for an edge read timeout of at least 3720 seconds, because a send may take 3600.
4. The gateway sends the pass to every cell. There is no switch in the server.

Undo on Cloud: the gateway stops sending the pass, and replies give the Home link again. The gateway keeps opening passes until the last one has ended, so a link that was given out still works.

Outcome check: in each app with only the connector, a photo from a phone and a PDF from a computer are saved by one link, as a Source with the assistant's title; the page says "Saved"; the assistant's next status read agrees.

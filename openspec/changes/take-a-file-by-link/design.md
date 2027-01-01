## Context

A ticket is a bearer secret for one upload. It fixes the login, the lane, the destination or the save call, the size limit and, when the assistant gave one, the digest. The sender in a shell reads the send's answer, which names the page and the `cite` that the assistant writes next. The personal page reads the same answer and shows the stored path and the hash.

Two halves are built from this contract: the server (this repository) and the gateway with its page (Substrate). Both halves test against `infra/contracts/upload-page-v1.json`, which holds the table of D4.

## Decisions

### D1. The link is `<origin>/upload/send#<page token>`

The page token stands in the fragment, which no request carries. On a personal server the origin is the server's. On Cloud it is the origin that the gateway names for the request, and the cell adds `page` only when the gateway says with the request that it serves the page (`Evermatter-Upload-Page: 1`). An older gateway says nothing, so the cell keeps the Home link of today. The gateway can therefore be released before or after the cell.

### D2. A page token of its own, for the same upload

The page token is `evermatter-upload-page:` and 64 hexadecimal digits. The server stores only its digest, beside the ticket's record. A claim with either token spends the one upload, so a file is taken once, whichever way it comes.

The reason is what an answer shows. The sender's answer names the stored page, and says "Already saved" when the bytes were there before. A person who passes a link on, or a chat that is shared, would pass on a way to ask whether a given file is in the memory. An answer to a page token holds only the fields of D4, and it does not tell a new file from an earlier copy.

Alternative: one token, and a form field that asks for the short answer. Rejected, because the holder of the link chooses the field.

### D3. What the page sends

`POST /upload` with `Authorization: Bearer <page token>` and a multipart form: `filename`, then `file`. The server takes lane, hold, destination and save call from the ticket, and refuses every other field, as today.

The person may pick a file with another name or type than the assistant expected, such as a photo in another format. The stored original keeps the picked file's name and its real type. The title, kind, reason and destination stay the assistant's. If the assistant gave a digest and the picked file differs, nothing is kept and the link stays usable. Today a ticket bound to a save refuses another file name, and a declared size must match. Both checks stay for the ticket in the reply and do not apply to a page token.

### D4. One table of answers

Each answer to a page token is JSON with `state`, `text`, `again` (whether this link takes another send) and, for `too_large`, `max_bytes`. The page shows `text` as plain text and nothing else.

| `state` | HTTP | `again` | `text` |
|---|---|---|---|
| `ready` | 200 | true | Pick the file. This link takes one file, up to 100 MB. |
| `saving` | 200 | false | The file has arrived and is being saved. |
| `saved` | 201 on the send, 200 on a read | false | Saved. You can close this page. |
| `not_saved` | the refusal's own | true | Not saved: {reason}. You can try again here. |
| `not_saved` | the refusal's own | false | Not saved: {reason}. Ask the assistant for a new link. |
| `held` | 202 | false | The file arrived, but it is not saved yet. Tell the assistant. |
| `unknown` | 202 | false | Whether it was saved is not known yet. This page looks again by itself. |
| `used` | 409 | false | This link has been used. Ask the assistant whether the file was saved. |
| `ended` | 410 | false | This link has ended. Ask the assistant for a new one. |
| `too_large` | 413 | true | Not saved: the file is larger than {limit}. Ask the assistant how to add a larger file. |
| `busy` | 503 with `Retry-After` | true | Not saved: Evermatter cannot save right now. Try again here in a minute. |

`ready` names the ticket's own limit. `held` covers a file in a hold, one that waits for a retry and one whose save was kept: in each the assistant can finish without the person. `used` is the answer to a send; a status read of a used link gives the state of its file instead.

`{reason}` is the sentence part that today's refusals give a person (`person_reason`). A refusal whose reason would name a stored page or an access rule reads "Evermatter did not take this file".

The gateway answers by itself only when the cell cannot: an unknown token reads `ended`, a cell that does not answer before the send reads `busy`, and a send whose answer is lost reads `unknown`.

### D5. A status read for the page

`GET /upload/send/status` with the page token answers with the same table. It works from the link's issue until the status record ends, an hour after the link does. It changes nothing and spends nothing.

After a lost answer the page reads the status after 2, 5, 10, 20 and 40 seconds. If the state is still `saving` or `unknown`, it shows: "Whether it was saved is not known yet. Ask the assistant to check."

An unknown, a malformed and an ended token get the same answer.

### D6. A second send

The link keeps at most one file. A send that kept nothing leaves it usable, up to five sends, as the ticket does today. A send while another one runs answers `saving` and takes no byte. A send after the file was kept answers `used`.

### D7. The page on a phone

A phone can unload the page while the camera or the file list is open. The page takes the token out of the address at once, as today, and keeps it in the tab's session storage until the state is `saved`, `used` or `ended`. Without storage the page works until it is reloaded, and then says that the link must be opened again from the chat.

The page shows the picked file's name before the send. It names the limit, and it refuses a larger file without sending it.

### D8. How long

A page link lives 60 minutes, and never longer than the login or the Cloud route behind it. A ticket for a shell keeps its 15 minutes: both tokens have their own end. Fifteen minutes is short for a person who must fetch a phone.

### D9. What the assistant does

The order in the reply stays: a file that the app holds goes in `files`; a shell with the skill sends the file; else the person gets the link. ChatGPT holds its attachments as handles, so the step says first that an attachment in this chat goes in `files` and needs no link.

After the send the assistant reads `uploads.status`, which keeps its full receipt. For a picture, the read carries the same `meaning` step that the sender's answer has.

A send that the client or the person refused stays refused. The assistant offers no link for it by itself. It says at most that the person can add the file, and how.

## Risks

- A link is a bearer secret. Who holds it can add one file to the memory and read nothing. It works once, for an hour at most, and ends with the login. The saved page records that the file came by a link.
- A stranger with the link can use it up, or save a wrong file under the assistant's title. The assistant sees the saved file's name in the status read, and the person can remove it.
- The words live in the server, so a gateway with its own page text could drift. The contract file holds the table, and both repositories test against it.

## Rollout

1. The server: page token, answers, status read, the personal page. On a personal server this is live with the release.
2. The gateway and its page, switched on for a canary cell.
3. The gateway names the page for every cell. There is no switch in the server.

Undo on Cloud: the gateway stops naming the page, and replies give the Home link again. Links that were given out answer `ended`.

Outcome check: in each app with only the connector, a photo from a phone and a PDF from a computer are saved by one link, as a Source with the assistant's title; the page says "Saved"; the assistant's next status read agrees.

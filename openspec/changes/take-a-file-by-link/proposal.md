## Why

An app that has only the connector cannot send a file from a disk. It has no shell, or its sandbox has no network, or it has no Evermatter skill. A personal server has a page for this case, but only for an Evidence ticket. A Source upload has no page, and a Cloud cell has none at all. There the person gets their Home page, where one file becomes an import and the assistant's title, kind and reason are lost.

The goal: in any app with the connector, the file is saved, or the person gets one link that takes this one file, on a computer or a phone.

## What changes

- Every upload of one file that is saved as it arrives gets a `page` link: a Source, and an Evidence file with a destination. A Cloud cell gives the link when its gateway serves the page.
- A save call can open an upload without a path, for a file that only the person can reach, such as a photo on a phone.
- The link carries a secret of its own. It opens the same upload as the ticket in the reply, but its answers say only what became of the file. They name no title, no path, no hash and no earlier copy. On Cloud the link also carries an encrypted pass, by which the gateway finds the cell and the login.
- The server writes the words that the page shows. The personal page and the Cloud page show that text unchanged, so the same state reads the same everywhere.
- The page can read what became of its file, also after the send's answer was lost.
- A reload of the page keeps the link usable, and the link takes a file for an hour.
- Every ticket reply that holds a status name has a `status` step, also on Cloud and also for a file in parts.
- A send that the client or the person refused stays refused. The assistant does not send the same file another way on its own.
- The server sends its own refusals whole, because the way out stands at their end. Only the header that repeats the sentence for the earlier sender stays within 1,024 bytes: it keeps the beginning and the end, and the answer's body holds the whole sentence. The link command and the comments of a link pass such a refusal on whole too.
- A transcription that comes with a file is kept whole up to 2,000,000 characters. Until now, a text above 100,000 characters was refused, and the captions of a long video were left out. A call that is too large for one request now says so and names the way on.

Not in this change: a page that sends a file in parts. A file above one request still has no link; the reply says so and names what takes it.

## Capabilities

### Modified Capabilities

- `client-artifact-preservation`: a page link for every upload that is saved as it arrives, on a personal server and on Cloud; the page's answers, words and status read.
- `attachment-source-ingestion`: which lifetime holds for a ticket, and which for its link.
- `link-capture`: the limit of a supplied transcript and of a caption track, and where a long one is kept.

## Impact

Server: `upload_handoff.py`, `server_transfer.py`, `file_routes.py`, `client_artifacts.py`, `commands.py`, `request_size.py`, `server.py`, `add.py`, `link_resolver.py`, `link_save.py`, `link_comments.py`, `upload_sessions.py`, `cloud_import_windows.py`, the skill's upload reference. Gateway: the page on Cloud, the pass, one relayed send and one relayed status read. The ticket, its lane, its limits and the shell send stay as they are. No stored data changes form.

The closest existing parts are the personal send page and the private status record. The gaps are Source tickets, Cloud, answers that name stored paths, and a page that loses its ticket on reload.

## Order

`name-a-way-on-without-the-skill` is released first. It puts one step after every send step, and that step names the person's Home page on Evermatter Cloud, or a page that files Evidence only on a personal server. This change replaces that way with the link of the same ticket, for each ticket that has one. Where a ticket has no link, the step of that change stays as it is. That change is archived before this one, so that this one can then modify the requirements "The way on is the Home page on Cloud" and "The way on is the ticket's page on a personal server" in the canonical specification.

`add-cloud-upload-sessions` also modifies the requirement "Upload handoffs state their limits and completion". The one that is archived last must carry the text of the other.

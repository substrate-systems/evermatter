## 1. Contract

- [ ] 1.1 Pass the strict gate and an independent critic.
- [ ] 1.2 Add `infra/contracts/upload-page-v1.json` with the tables, the routes, the header, the token's form, the pass, the proof of each route and every sentence that a page shows.

## 2. Server

- [ ] 2.1 Let `upload` omit `path` on both save calls; its reply holds the link and no send step, and without a link the call opens nothing.
- [ ] 2.2 Issue a page secret for each upload that is saved on arrival; keep its digest, login and both ends with the status record; keep the upload's own record until the later end; give every such upload a status name; spend both secrets with one claim.
- [ ] 2.3 Answer a page token from the tables only, on the send and on `GET /upload/send/status`; record when the last byte has come; give a broken connection its own code; end a send that brings no byte for 60 seconds.
- [ ] 2.4 Keep the picked file's name and type for a page send, with the ticket's digest check.
- [ ] 2.5 Give `page` on a Cloud cell when the gateway sends a pass; relay-facing routes need the gateway's proof.
- [ ] 2.6 Count open links apart from open tickets, and end the oldest unused link at the limit.
- [ ] 2.7 Test that the output filters of the server pass the link unchanged.
- [ ] 2.8 Add the `status` step to each reply that holds a status name.
- [ ] 2.9 Put the order of ways and the refusal rule in the reply's steps, the upload guide and the skill reference.
- [ ] 2.10 Carry the `meaning` step of a picture in `uploads.status`, and say there that the file came by the link.
- [ ] 2.11 After `name-a-way-on-without-the-skill` is archived, modify its requirements "The way on is the Home page on Cloud" and "The way on is the ticket's page on a personal server" in this change.

## 3. Personal page

- [ ] 3.1 Show the server's text, keep the token in session storage, read the status after a lost answer, name the limit, take a changed fragment, offer "Copy link".

## 4. Gateway and Cloud page

- [ ] 4.1 Serve the page, send the pass to the cell, strip the header from clients, relay the send and the status read.
- [ ] 4.2 Give the gateway's own answers from the table, and never deny a file after its bytes were relayed.

## 5. Proof

- [ ] 5.1 Test each state of the table on both lanes, and the two tokens against each other.
- [ ] 5.2 In each app with only the connector, save a photo from a phone and a PDF from a computer by one link.

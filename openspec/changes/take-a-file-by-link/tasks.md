## 1. Contract

- [ ] 1.1 Pass the strict gate and an independent critic.
- [ ] 1.2 Add `infra/contracts/upload-page-v1.json` with the table, the routes, the header and the token's form.

## 2. Server

- [ ] 2.1 Issue a page token for each one-file ticket; store its digest; spend both with one claim.
- [ ] 2.2 Answer a page token with the table only, on the send and on `GET /upload/send/status`.
- [ ] 2.3 Keep the picked file's name and type for a page send, with the ticket's digest check.
- [ ] 2.4 Give `page` on a Cloud cell when the gateway names it; relay-facing routes need the gateway's proof.
- [ ] 2.5 Add the `status` step to each reply that holds a status name.
- [ ] 2.6 Put the order of ways and the refusal rule in the reply's steps, the upload guide and the skill reference.
- [ ] 2.7 Carry the `meaning` step of a picture in `uploads.status`.

## 3. Personal page

- [ ] 3.1 Show the server's text, keep the token in session storage, read the status after a lost answer, name the limit.

## 4. Gateway and Cloud page

- [ ] 4.1 Serve the page, relay the send and the status read, and name the page to the cell.
- [ ] 4.2 Give the gateway's own answers from the table.

## 5. Proof

- [ ] 5.1 Test each state of the table on both lanes, and the two tokens against each other.
- [ ] 5.2 In each app with only the connector, save a photo from a phone and a PDF from a computer by one link.

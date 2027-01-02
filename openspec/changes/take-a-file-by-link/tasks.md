## 1. Contract

- [x] 1.1 Pass the strict gate and an independent critic.
- [x] 1.2 Add `infra/contracts/upload-page-v1.json` with the tables, the routes, the header, the token's form, the pass, the proof of each route and every sentence that a page shows.

## 2. Server

- [x] 2.1 Let `upload` omit `path` on both save calls; its reply holds the link and no send step, and without a link the call opens nothing.
- [x] 2.2 Issue a page secret for each upload that is saved on arrival; keep its digest, login and both ends with the status record; keep the upload's own record until the later end; give every such upload a status name; spend both secrets with one claim.
- [x] 2.3 Answer a page token from the tables only, on the send and on `GET /upload/send/status`; record when the last byte has come; give a broken connection its own code; end a send that brings no byte for 60 seconds.
- [x] 2.4 Keep the picked file's name and type for a page send, with the ticket's digest check.
- [x] 2.5 Give `page` on a Cloud cell when the gateway sends a pass; relay-facing routes need the gateway's proof.
- [x] 2.6 Count open links apart from open tickets, and end the oldest unused link at the limit.
- [x] 2.7 Test that the output filters of the server pass the link unchanged.
- [x] 2.8 Add the `status` step to each reply that holds a status name.
- [x] 2.9 Put the order of ways and the refusal rule in the reply's steps, the upload guide and the skill reference.
- [x] 2.10 Carry the `meaning` step of a picture in `uploads.status`, and say there that the file came by the link.
- [x] 2.11 End a page's send after the longest time from its claim, and answer a send that broke off with 400.
- [x] 2.12 Let `cancel_uploads` end an upload that has no whole file, by its status name, also one in parts that was given up.
- [x] 2.13 Drop what does not print from a picked file's name, cut a name that is too long for the disk, and keep the name out of the outcome when the agent gave no title.
- [x] 2.14 Write one log line, without a secret, when a Cloud request brings a page token without the gateway's proof.
- [x] 2.15 Give the listed edition of the plugin the link as its way for a file that it cannot send.
- [ ] 2.16 After `name-a-way-on-without-the-skill` is archived, modify its requirements "The way on is the Home page on Cloud" and "The way on is the ticket's page on a personal server" in this change.
- [x] 2.17 Tell OpenAI's apps the three ways apart: an attached file goes in `files`, a file on a computer with a shell goes by its path, and a file that only the person has gets the link. Verify: `test_an_attached_file_whose_address_did_not_come_names_the_upload` passes, and the package build finds each passage that it replaces.

## 3. Personal page

- [x] 3.1 Show the server's text, keep the token in session storage, read the status after a lost answer, name the limit, take a changed fragment, offer "Copy link".
- [x] 3.2 Read on without an end before the first send, start again for another link, and forget the token at every end that takes no other send.

## 4. Gateway and Cloud page

- [x] 4.1 Let `GET /upload/send` and `GET /upload/send/status` through the Cloud edge in the chart.
- [ ] 4.2 Roll the chart out, and see both paths reach the gateway, before the gateway sends its first pass.
- [ ] 4.3 Serve the page, send the pass to the cell, strip the header from clients, relay the send and the status read.
- [ ] 4.4 Give the gateway's own answers from the table, and never deny a file after its bytes were relayed.

## 5. Proof

- [x] 5.1 Test each state of the table on both lanes, and the two tokens against each other.
- [ ] 5.2 In each app with only the connector, save a photo from a phone and a PDF from a computer by one link.

## 6. Limits that cut what a reader needs

- [x] 6.1 Send the server's own refusals whole: a file that failed, a save on arrival that failed or was kept, and the reason of a stopped import window. Keep the bound on the text of a fault. The header of a long sentence keeps its beginning and its end. Verify: `tests/test_attachment_custody.py`, `tests/test_one_step_upload.py`, `tests/test_cloud_import_windows.py`, `tests/test_link_save.py`.
- [x] 6.2 Keep a transcription of up to 2,000,000 characters whole, on part pages for a Source as for Evidence, and the captions of a long video with it. An app's call reaches that limit through the tool surface, and a video is never lost for its captions. Verify: `tests/test_long_transcriptions.py`, `tests/test_long_transcriptions_served.py`, `tests/test_link_save.py`.

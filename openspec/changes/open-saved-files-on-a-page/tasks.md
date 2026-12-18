## 1. The agent's call

- [ ] 1.1 Add `start_sec`, `end_sec` and `pdf_page` to `download_files`, with the refusals of the spec. Mint a page grant with its own delivery audience. Return `link` and `lasting_link`, and lead the outcome with the sentence for the person. Keep the Cloud link and state the moment in words.
- [ ] 1.2 Test the reply on four installs: HTTPS with a sign-in, HTTPS without one, no HTTPS address, and Cloud. Failure it catches: the agent gives a person a lasting address that can never open.

## 2. The page and its bytes

- [ ] 2.1 Add the static page with its script and style hashes. Add the routes for the pass, the opening request, the bytes and the download.
- [ ] 2.2 Keep the proven digest of each file version in memory where originals are held, for a bounded number of files. Stream page replies without a download slot, and repeat the access check once a minute.
- [ ] 2.3 Draw a PDF page in the existing bounded PDF reader.
- [ ] 2.4 Compare the answers for an unknown id, a withheld file, a removed file and a doubled id. Do this with a pass and with a session. Include a file that is withheld between two byte requests. Failure it catches: the page confirms that a withheld file exists, or plays on.
- [ ] 2.5 Test a stored HTML file, an SVG, and a PNG name with HTML bytes and a stored type of `text/html`. Failure it catches: a saved web page runs a script with the owner's session.
- [ ] 2.6 Test one open and five seeks, and count the bytes read from the file. Failure it catches: each seek reads and hashes a whole recording again.
- [ ] 2.7 Test a kept address after a rename, after a removal, and after a restore from the trash. Failure it catches: a reorganised folder breaks the links in old notes.

## 3. The remembered browser

- [ ] 3.1 Add the second use of the owner sign-in and the browser session under its own audience. Add `Forget this browser`, and name these sessions in `evermatter auth sessions`.
- [ ] 3.2 Test a browser session at `/mcp`, the REST API, `/upload` and `/download`, as a cookie and as a bearer token. Test a pass at another file. Failure it catches: a stolen viewing cookie opens the whole memory.
- [ ] 3.3 Test a restart, a sign-in, and an end with `evermatter auth revoke`. Failure it catches: a kept address stays dead after a restart, or a lost phone keeps its access.

## 4. Proof in real use

- [ ] 4.1 Run the page from a real server in Chrome and in a WebKit build, at desktop and phone width. Use a long recording and a long video with its index at the end of the file. For each: open the link from another site, play at the moment, seek back and forward, and play after the grant has expired. Open a PDF at its page, an image, and a format that the browser cannot play. Keep the screenshots. Failure it catches: a player that cannot seek, or a page that its own security policy breaks.
- [ ] 4.2 Run the agent flow on real models, before and after, within an agreed budget. Ask to hear or see a quoted moment, in plain and in unclear words, with and without a known time. Ask also for a file that does not exist. Count replies that give the page link with the right moment, and replies that invent a time. If agents do not find the call, name it in the reply of `read_media`.
- [ ] 4.3 After release, open one link from a chat app on a real phone. Open a PDF link too. This step needs the owner's device. Expected result: each opens at the quoted moment with no sign-in.

## 5. Ship

- [ ] 5.1 Update the download guide, the deployment guide, the tool reference, the shipped skill and the generated capability list. Say how to end a remembered browser.
- [ ] 5.2 Add the user note, for example "Links to saved recordings, videos, pictures and PDFs now open a page at the quoted moment, on your phone or computer."
- [ ] 5.3 Refresh the tool list in clients that cache it.
- [ ] 5.4 Archive this change with `openspec archive`, with the strict gate before and after.

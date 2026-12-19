## 1. A check on real phones

- [ ] 1.1 Put a static probe page with made-up files on an HTTPS address, with the headers of the design. Open it from a chat app on an iPhone and an Android phone. Check that the fragment arrives, that audio and video seek and resume after a long pause, and what `Open PDF` does. The release waits for this step; the build does not. Expected result: the design is corrected where a phone differs.

## 2. One proof for each file version

- [ ] 2.1 Remember proven digests behind `media_store.cached_sha256`, and share one running proof. Add the background proof with its limits and its progress.
- [ ] 2.2 Test a proof that takes longer than the request budget. Failure it catches: a large recording looks like a missing file.
- [ ] 2.3 Test many tabs and five seeks after a restart, and count the bytes read. Failure it catches: each tab or seek reads the whole recording again.
- [ ] 2.4 Test a proof that fails, a disk that stops answering, and slow downloads in both slots. Failure it catches: the page says `Opening the file…` for ever.

## 3. The agent's call

- [ ] 3.1 Add `start_sec`, `end_sec` and `pdf_page` to `download_files`, and mint the page grant from the recorded digest. Return the outcome, `link` and `lasting_link` of the design. Put the page link in the audio and image replies of `read_media`.
- [ ] 3.2 Test the reply on the installs of D5, for a memory page without an id, and on Cloud. Failure it catches: the agent gives a person a link that can never open.

## 4. The page and its bytes

- [ ] 4.1 Add the static page, and the routes for the grant, the state, the bytes and the download. Add the pass with its bounds, and the limits for open replies.
- [ ] 4.2 Compare the answers for an unknown id, a withheld file, a removed file and a doubled id. Use a pass and a session, before and after the proof, and withhold one file during play. Failure it catches: the page confirms that a withheld file exists, or plays on.
- [ ] 4.3 Test a stored HTML file, an SVG, and a PNG name with HTML bytes. Failure it catches: a saved web page runs a script with the owner's session.
- [ ] 4.4 Test a kept address after a rename, a removal, and a restore from the trash. Failure it catches: a reorganised folder breaks the links in old notes.
- [ ] 4.5 Test paused players up to the limits, beside an agent's download. Failure it catches: forgotten tabs hold files open or block every download.
- [ ] 4.6 Test one governed playback with many ranges. Failure it catches: each seek writes a receipt, or none is written.

## 5. The remembered browser

- [ ] 5.1 Add the sign-in link, the browser session under its own audience, `Sign out`, and the sweep. Name these sessions in `evermatter auth sessions`.
- [ ] 5.2 Test a browser session at `/mcp`, the REST API, `/upload` and `/download`, as a cookie and as a bearer token. Test a pass at another file. Failure it catches: a stolen viewing cookie opens the whole memory.
- [ ] 5.3 Test a post from another site to the grant route and to `Sign out`. Failure it catches: another site signs the owner out.
- [ ] 5.4 Test a restart, a sign-in and `evermatter auth revoke`. Then make the session store unreadable while a cached answer exists. Failure it catches: a lost phone keeps its access, or a busy store looks like a sign-out.

## 6. Proof in real use

- [ ] 6.1 Run a real server in Chrome and in a WebKit build, at desktop and phone width. Use a long recording and a long video. Failures it catches: a player that cannot seek, a control that the page's policy blocks, and a tab that ends another. Keep screenshots of these steps:
  1. Open two links from another site in two tabs, and play both. Open a second link to one of the files.
  2. Play at the moment, seek back and forward, and reload.
  3. End the passes, press `Sign in`, finish the sign-in, and play at the same moment.
  4. Press `Sign out`, and check that both tabs stop.
  5. Open an image, a PDF at its page, a damaged PDF, and a format that the browser cannot play.
- [ ] 6.2 Run the agent flow on real models, before and after, within an agreed budget. Ask to hear or see a quoted moment, in plain and in unclear words, with and without a known time. Ask also for a file that does not exist. Count replies that give the page link with the right moment, and replies that invent a time.

## 7. Ship

- [ ] 7.1 Update the docs that the proposal names, the purpose text of `audio-moments` and the generated capability list. Say how to end a remembered browser.
- [ ] 7.2 Add the user note: "Links to saved recordings, videos, pictures and PDFs now open at the quoted moment, on your phone or computer."
- [ ] 7.3 Release after task 1.1. Refresh the tool list in clients that cache it.
- [ ] 7.4 Archive this change with `openspec archive`, with the strict gate before and after.

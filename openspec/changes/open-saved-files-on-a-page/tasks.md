## 1. The phone probe, before sections 3, 4 and 5

- [ ] 1.1 Build the probe of D13 outside the repository. Give it the real cookie, byte ranges, timed cut, sign-in link and headers, and each fallback. Give it its own port and temporary tunnel. Ask the person for one tap on each phone. Failure it catches: a phone's player leaves out the cookie, and the first click plays nothing.
- [ ] 1.2 Write what each phone showed into D13. Where a row applies, correct the design and each requirement that it changes; the rows on the fragment and the cookie change `specs/saved-file-page/spec.md`. Stop the probe and its tunnel. Start sections 3, 4 and 5 only when at least one phone has finished the probe; section 2 can start at once. Expected result: each row of D13 has an answer, or names the phone that nobody could test.

## 2. One proof for each file version

- [ ] 2.1 Remember proven digests behind `media_store.cached_sha256`, and share one running proof. Add the background reader with its turns, its limits and its progress. Make `/download` and the excerpt fetch wait for the proof before they take a slot.
- [ ] 2.2 Test a proof that takes longer than the request budget. Failure it catches: a large recording looks like a missing file.
- [ ] 2.3 Test many tabs and five seeks after a restart, and count the bytes read. Failure it catches: each tab or seek reads the whole recording again.
- [ ] 2.4 Test a proof that fails, a disk that stops answering, and slow downloads in both slots. Failure it catches: the page says `Opening the file…` for ever.
- [ ] 2.5 Test a picture that opens during the proof of a long recording, and two downloads that wait for a proof. Failure it catches: the picture waits for the recording, or the two downloads block the proof that they need.

## 3. The agent's call

- [ ] 3.1 Make `companions.prove_original` the one source of a digest for access checks, as D11 says, also for pooled and evicted originals. This removes the private copy of a frame's video; update the test that counts that copy. Then add `start_sec`, `end_sec` and `pdf_page` to `download_files`, and return the outcome, `link` and `lasting_link` of the design. Make the page link in the one function of D11, also for the audio and image replies of `read_media`.
- [ ] 3.2 Test the reply on the installs of D5, for a memory page without an id, and on Cloud. Test a missing file, a cut-short file, and an evicted file that can and cannot come back. Run these through `download_files`, the audio reply and the image reply. Failure it catches: the agent gives a person a link that can never open.
- [ ] 3.3 Call `download_files` and `read_media` through `invoke_command`, under a rule by tag that the path cannot decide. Use a caller with and without an authorization session. Use a resident, an evicted and a protected original, and a frame of a video. Fetch the excerpt under the same rule. Assert that no read returns the whole file, and that `download_files` still names it. Then change bytes at the same size, and assert that `read_media` withholds the file. Failures it catches: a check holds a whole recording in memory, calls an evicted file missing, or releases changed content on its old record.

## 4. The page and its bytes

- [ ] 4.1 Add the static page, and the routes for the grant, the state, the bytes and the download. Add the pass with its bounds, and the limits for open replies.
- [ ] 4.2 Compare the answers for an unknown id, a withheld file, a removed file and a doubled id. Use a pass and a session, before and after the proof, and withhold one file during play. Failure it catches: the page confirms that a withheld file exists, or plays on.
- [ ] 4.3 Test a stored HTML file, an SVG, and a PNG name with HTML bytes. Failure it catches: a saved web page runs a script with the owner's session.
- [ ] 4.4 Test a kept address after a rename, a removal, and a restore from the trash. Failure it catches: a reorganised folder breaks the links in old notes.
- [ ] 4.5 Test paused players up to the limits, beside an agent's download. Failure it catches: forgotten tabs hold files open or block every download.
- [ ] 4.6 Test one governed playback with many ranges, under a rule by tag. Failure it catches: each seek writes a receipt, or none is written, or a check holds the whole recording in memory.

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
  4. Open a new link in one tab, press `Sign out` in the other, and check that only the tab of the new link plays on.
  5. Open an image, a PDF at its page, a damaged PDF, and a format that the browser cannot play.
- [ ] 6.2 Run the agent flow on real models, before and after, within an agreed budget. Ask to hear or see a quoted moment, in plain and in unclear words, with and without a known time. Ask also for a file that does not exist. Count replies that give the page link with the right moment, and replies that invent a time.

## 7. Ship

- [ ] 7.1 Update the docs that the proposal names, the purpose text of `audio-moments` and the generated capability list. Say how to end a remembered browser.
- [ ] 7.2 Add the user note: "Links to saved recordings, videos, pictures and PDFs now open at the quoted moment, on your phone or computer."
- [ ] 7.3 Release. Refresh the tool list in clients that cache it.
- [ ] 7.4 Send the person one real link to a recording, in a chat app on each phone. Ask the person to tap it, press play, and pause for more than 2 minutes before playing on. Then ask for a tap on the kept address and the sign-in. Read the rest from the server's log. Failure it catches: the released page fails on a phone although the probe passed. The change is not done before this step.
- [ ] 7.5 Archive this change with `openspec archive`, with the strict gate before and after.

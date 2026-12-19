The change `prove-a-large-file-once` lands first. Before it lands, tasks 1.1 and 1.2 can start at once. Tasks 3.1 and 4.1 to 4.3 can start after 1.2. Every other task needs it.

## 1. The phone probe, before sections 2, 3 and 4

- [ ] 1.1 Build the probe of D13 outside the repository. Give it the real cookie, byte ranges, timed cut, sign-in link and headers, and each fallback. Give it its own port and temporary tunnel. Ask the person for one tap on each phone. Failure it catches: a phone's player leaves out the cookie, and the first click plays nothing.
- [ ] 1.2 Write what each phone showed into D13. Where a row applies, correct the design and each requirement that it changes; the rows on the fragment and the cookie change `specs/saved-file-page/spec.md`. Stop the probe and its tunnel. Start sections 2, 3 and 4 only when at least one phone has finished the probe. Expected result: each row of D13 has an answer, or names the phone that nobody could test.

## 2. The agent's call

- [ ] 2.1 Add `start_sec`, `end_sec` and `pdf_page` to `download_files`, and return the outcome, `link` and `lasting_link` of the design. Make the page link in the one function of D11, also for the audio and image replies of `read_media`.
- [ ] 2.2 Test the reply on the installs of D5, for a memory page without an id, and on Cloud. Test each row of the table in D11 through `download_files`, the audio reply and the image reply. Failure it catches: the agent gives a person a link that can never open, or calls a file missing while it is checked.

## 3. The page and its bytes

- [ ] 3.1 Add the static page, the route for the grant, and the pass with its bounds.
- [ ] 3.2 Add the routes for the state, the bytes and the download, and the limits for open replies. Let the background proof report the share that it has read, and answer without a wait.
- [ ] 3.3 Open a long recording in two tabs while two other proofs run. Then restart the server during play, and let one proof fail. Failures it catches: the page says `Opening the file…` for ever, reads the recording once for each tab, or sends bytes before the proof.
- [ ] 3.4 Compare the answers for an unknown id, a withheld file, a removed file and a doubled id. Use a pass and a session, before and after the proof, and withhold one file during play. Failure it catches: the page confirms that a withheld file exists, or plays on.
- [ ] 3.5 Test a stored HTML file, an SVG, and a PNG name with HTML bytes. Failure it catches: a saved web page runs a script with the owner's session.
- [ ] 3.6 Test a kept address after a rename, a removal, and a restore from the trash. Failure it catches: a reorganised folder breaks the links in old notes.
- [ ] 3.7 Test paused players up to the limits, beside an agent's download. Failure it catches: forgotten tabs hold files open or block every download.
- [ ] 3.8 Test one governed playback with many ranges. Failure it catches: each seek writes a receipt, or none is written.

## 4. The remembered browser

- [ ] 4.1 Add the sign-in link, the browser session under its own audience, `Sign out`, and the sweep. Name these sessions in `evermatter auth sessions`.
- [ ] 4.2 Test a browser session at `/mcp`, the REST API, `/upload` and `/download`, as a cookie and as a bearer token. Test a pass at another file. Failure it catches: a stolen viewing cookie opens the whole memory.
- [ ] 4.3 Test a post from another site to the grant route and to `Sign out`. Failure it catches: another site signs the owner out.
- [ ] 4.4 Test a restart, a sign-in and `evermatter auth revoke`. Then make the session store unreadable while a cached answer exists. Failure it catches: a lost phone keeps its access, or a busy store looks like a sign-out.

## 5. Proof in real use

- [ ] 5.1 Run a real server in Chrome and in a WebKit build, at desktop and phone width. Use a long recording and a long video. Failures it catches: a player that cannot seek, a control that the page's policy blocks, and a tab that ends another. Keep screenshots of these steps:
  1. Open two links from another site in two tabs, and play both. Open a second link to one of the files.
  2. Play at the moment, seek back and forward, and reload.
  3. End the passes, press `Sign in`, finish the sign-in, and play at the same moment.
  4. Open a new link in one tab, press `Sign out` in the other, and check that only the tab of the new link plays on.
  5. Open an image, a PDF at its page, a damaged PDF, and a format that the browser cannot play.
- [ ] 5.2 Run the agent flow on real models, before and after, within an agreed budget. Ask to hear or see a quoted moment, in plain and in unclear words, with and without a known time. Ask also for a file that does not exist, and for one that is still being checked. Count replies that give the page link with the right moment, and replies that invent a time.

## 6. Ship

- [ ] 6.1 Update the docs that the proposal names, the purpose text of `audio-moments` and the generated capability list. Say how to end a remembered browser.
- [ ] 6.2 Add the user note: "Links to saved recordings, videos, pictures and PDFs now open at the quoted moment, on your phone or computer."
- [ ] 6.3 Release. Refresh the tool list in clients that cache it.
- [ ] 6.4 Send the person one real link to a recording, in a chat app on each phone. Ask the person to tap it, press play, and pause for more than 2 minutes before playing on. Then ask for a tap on the kept address and the sign-in. Read the rest from the server's log. Failure it catches: the released page fails on a phone although the probe passed. The change is not done before this step.
- [ ] 6.5 Archive this change with `openspec archive`, with the strict gate before and after.

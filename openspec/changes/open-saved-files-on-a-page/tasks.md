## 1. The phone probe, before the build

- [ ] 1.1 Build the probe of D13 outside the repository. Give it the real cookie, byte ranges, timed cut, sign-in link and headers, and each fallback. Give it its own port and temporary tunnel. Ask each person for one visit, as D13 says. Failure it catches: a phone's player leaves out the cookie, and the first click plays nothing.
- [ ] 1.2 Write what each phone showed into D13. Where a row applies, correct the design and each requirement that it changes; the rows on the fragment and the cookie change `specs/saved-file-page/spec.md`. Stop the probe and its tunnel. Start the build only when at least one phone has finished the probe. Expected result: each row of D13 has an answer, or names the phone that nobody could test.

## 2. The agent's call

- [ ] 2.1 Add `start_sec`, `end_sec` and `pdf_page` to `download_files`, and return the outcome, `link` and `lasting_link` of the design. Make the page link in the one function of D11, also for the audio and image replies of `read_media`.
- [ ] 2.2 Test the reply on the installs of D5, for a memory page without an id, and on Cloud. Test a missing, a cut-short and an evicted file through `download_files`, the audio reply and the image reply. Failure it catches: the agent gives a person a link that can never open, or today's answer changes.

## 3. The page and its bytes

- [ ] 3.1 Add the static page, and the routes for the grant, the state, the bytes and the download. Add the pass with its bounds, and the limits for open replies.
- [ ] 3.2 Add the proof of D7 for these routes only, with its one reader, its turns, its limits and its progress. Let the read of `download_files` count.
- [ ] 3.3 Open a long recording in many tabs after a restart, and a picture beside it. Seek, and count the bytes read. Failures it catches: each tab or seek reads the whole recording again, or the picture waits for the recording.
- [ ] 3.4 Test a proof that fails, a disk that stops answering, a restore that fails, and files that hold every turn until the wait limit. Failure it catches: the page says `Opening the file…` for ever instead of the reason, such as a busy server.
- [ ] 3.5 Under a rule by path, ask for bytes before the page says that the file is ready. Then open the file and seek ten times. Failure it catches: bytes leave before the proof and the decision of `/download`, or the log holds no receipt, or one for each seek.
- [ ] 3.6 Compare the answers for an unknown id, a removed file and a doubled id, with a pass and a session. Remove one file during play. Add a file that only a rule by tag can decide, and also ask `download_files` for it. Failures it catches: the page confirms that a file exists, or plays on, or the agent loses the raw link.
- [ ] 3.7 Test a stored HTML file, an SVG, and a PNG name with HTML bytes. Failure it catches: a saved web page runs a script with the owner's session.
- [ ] 3.8 Test a kept address after a rename, a removal, and a restore from the trash. Failure it catches: a reorganised folder breaks the links in old notes.
- [ ] 3.9 Test paused players up to the limits, beside an agent's download. Failure it catches: forgotten tabs hold files open or block every download.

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
- [ ] 5.2 Run the agent flow on real models, before and after, within an agreed budget. Ask to hear or see a quoted moment, in plain and in unclear words, with and without a known time. Ask also for a file that does not exist. Count replies that give the page link with the right moment, and replies that invent a time.

## 6. Ship

- [ ] 6.1 Update the docs that the proposal names, the purpose text of `audio-moments` and the generated capability list. Name both limits in the download guide. Say how to end a remembered browser.
- [ ] 6.2 Add the user note: "Links to saved recordings, videos, pictures and PDFs now open at the quoted moment, on your phone or computer."
- [ ] 6.3 Release. Refresh the tool list in clients that cache it.
- [ ] 6.4 Send the person one real link to a recording, in a chat app on each phone. Ask the person to tap it, press play, and pause for more than 2 minutes before playing on. Then ask for a tap on the kept address and the sign-in. Read the rest from the server's log. Failure it catches: the released page fails on a phone although the probe passed. The change is not done before this step.
- [ ] 6.5 Archive this change with `openspec archive`, with the strict gate before and after.

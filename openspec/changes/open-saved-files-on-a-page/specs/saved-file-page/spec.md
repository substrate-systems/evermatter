## ADDED Requirements

### Requirement: The address names the page and the moment only

A personal server with an HTTPS address SHALL serve the saved-file page at `/open/<page id>`. The id SHALL be the stable id of the memory page that holds the file, and the server SHALL resolve it at each request. The address SHALL hold the moment as `t=<start>-<end>` in seconds or `page=<number>`. It SHALL hold no path, title or file name.

#### Scenario: A kept address after a rename

- **WHEN** a person keeps the address of a recording, and the recording and its memory page are then renamed
- **THEN** the same address opens the recording at the same moment

### Requirement: download_files takes a moment

`download_files` SHALL take `start_sec` and `end_sec`, or `pdf_page`, with exactly one page in `pages`. It SHALL refuse an end at or before the start, and a moment that the kind of file lacks. Each refusal SHALL name the argument to change. No new tool SHALL be added.

#### Scenario: A page number for a recording

- **WHEN** an agent asks for a recording with `pdf_page` 5
- **THEN** the call is refused, and the refusal says to use `start_sec` and `end_sec`

### Requirement: The reply leads with what opens

When a page link exists, the outcome SHALL lead with a sentence that the agent can repeat as is. The sentence SHALL name what opens and the moment, and the link SHALL follow it. The raw download link SHALL be marked as the agent's own fetch. Wherever `read_media` offers a person a link to an original, it SHALL offer this link.

#### Scenario: A person asks to hear the quote

- **WHEN** an agent asks for a recording from 3080 to 3110 seconds
- **THEN** the outcome starts with `The recording opens at 51:20 on your own device:` and the link

### Requirement: The reply promises only a file that can open

Before a call gives a page link, the server SHALL open the original, compare its size with the record and decide release. No access check of the call SHALL hold a whole original in memory. An evicted original SHALL be decided from its record, and get a link only when the checks before a restore pass. The reply SHALL then say that the file has to come back from storage and that this can fail. Otherwise it SHALL hold no page link and give the reason, the same for a withheld and a missing file.

#### Scenario: A recording that is gone or cut short

- **WHEN** an agent asks for a recording whose file is missing or shorter than recorded
- **THEN** the call is refused, and no reply says that the recording opens

#### Scenario: A recording in storage

- **WHEN** an agent asks for an evicted recording, and the checks before a restore pass
- **THEN** the outcome says that it first has to come back from storage, which can fail, the link follows, and the restore has started

#### Scenario: A recording that cannot come back

- **WHEN** an agent asks for an evicted recording, and the disk has no room for it
- **THEN** the reply holds no page link and says why

#### Scenario: A rule by tag

- **WHEN** the path cannot decide a rule by tag, and an agent asks for a long recording
- **THEN** the reply names the recording with its link, and no check, the reply filter included, has held the whole recording in memory

### Requirement: The reply states who can open the link

Every reply with a page link, `read_media` included, SHALL say that anyone who opens the link within 15 minutes can view and download this one file for up to 4 hours. With an owner sign-in, it SHALL hold `lasting_link`, the address without a grant, and say that it needs that sign-in. Otherwise it SHALL say that later opens need a new link. Without an HTTPS address or a unique page id, it SHALL give no page link and name what is missing.

#### Scenario: A server without an owner sign-in

- **WHEN** an agent asks for a file on a server with an HTTPS address and no owner sign-in
- **THEN** the reply holds `link` and no `lasting_link`

### Requirement: The first click opens without a sign-in

The link SHALL carry a grant of at most 15 minutes in the URL fragment. The page SHALL exchange it for a pass. A pass SHALL open this one file, with the bytes that the grant names, in this browser for 4 hours. It SHALL act as the caller that asked for the link. It SHALL end at its end time, at a restart, or when that caller's login ends. No reply SHALL outlive it.

#### Scenario: A long recording on the first click

- **WHEN** a person opens the link within 15 minutes and plays the recording for an hour
- **THEN** play, seeking and a reload still work after the grant has expired

### Requirement: One open file never ends another

Each pass SHALL have its own cookie, limited to the path of its page. A new grant for the same page SHALL extend that pass. One grant SHALL give passes to at most 20 browsers. The server SHALL hold a bounded number of passes, far above real use. Past the bound, it SHALL drop the one that ends first.

#### Scenario: Two links in two tabs

- **WHEN** a person opens links to two recordings in two tabs, and then a second link to the first recording
- **THEN** both recordings play on and still seek

### Requirement: The address alone opens nothing

The server SHALL send the same static page for every address. A visitor without a pass or a session SHALL get the same answer for every id. A request that does not run the page SHALL create no pass or session, and SHALL NOT use up the grant.

#### Scenario: A chat app fetches a preview

- **WHEN** a chat app fetches the link before the person opens it
- **THEN** the preview names no file, and the person's first click still opens the file

### Requirement: The owner signs in from the page

Without a pass, the page SHALL offer `Sign in`, an ordinary link that starts the existing owner sign-in and returns to the same address. The state SHALL stay bound to the browser that started it. Only the configured owner SHALL get a browser session. It SHALL last 90 days, with no renewal. Its cookie SHALL be `HttpOnly`, `Secure` and `SameSite=Strict`, with the path `/open`.

#### Scenario: A kept address after a restart

- **WHEN** the server has restarted and the owner signs in at a kept address
- **THEN** the file opens at its moment, and another address opens in that browser without a sign-in

#### Scenario: Another account signs in

- **WHEN** a person signs in with an account that is not the owner's
- **THEN** the browser gets no session, and the person reads that the owner's account is needed

### Requirement: The page says why a sign-in is not possible

Without an owner sign-in on the server, the page SHALL say that sign-in is not set up, and SHALL NOT show `Sign in`. It SHALL tell the person to ask for a new link. When the server cannot read the session store, the page SHALL say that it cannot check the sign-in now and offer `Try again`. It SHALL then send no file bytes and end no session.

#### Scenario: The session store cannot be read

- **WHEN** a remembered browser opens an address while the session store cannot be read
- **THEN** the page offers `Try again`, and the same session opens the file after the store recovers

### Requirement: A remembered browser can only view

A browser session SHALL open files on this page and nothing else. Every other route SHALL refuse it, as a cookie and as a bearer token. Only the exchange of a grant and `Sign out` SHALL change access from the page. Each SHALL carry the server's own `Origin`.

#### Scenario: A stolen session at another route

- **WHEN** a request presents a browser session to `/mcp`, the REST API, `/upload` or `/download`
- **THEN** each route refuses it

#### Scenario: A request from another site

- **WHEN** another site posts to `Sign out` from the owner's browser
- **THEN** the server refuses the request, and the browser stays signed in

### Requirement: The owner can end a remembered browser

`Sign out` on the page, the existing session command and a change of the owner account SHALL end a browser session. `Sign out` SHALL also end the pass for this file, and the page SHALL then say that other files opened from a link stay open. The session list SHALL name it as a browser. Each request SHALL check the session against the store, never against a cached answer. The existing sweep SHALL remove the records of ended sessions after their expiry.

#### Scenario: A lost phone

- **WHEN** the owner ends the phone's session from the command line
- **THEN** the next request from that phone gets the signed-out page

### Requirement: A withheld file answers as a missing file

One equal answer SHALL cover an unknown id, a withheld file, a removed file and an id on several memory pages. This SHALL hold with a pass and with a session. Before a file is proven, the recorded digest SHALL decide its release. A withheld file SHALL show no waiting or failed state.

#### Scenario: A withheld recording after a restart

- **WHEN** governance withholds an unproven recording, and the caller opens its address and an unknown id
- **THEN** both answers have the same status, headers and body

### Requirement: Access is checked at each request and during a long reply

The server SHALL check the pass or session and the full release of the file at each open and each byte request. While a reply still sends, it SHALL repeat the check at least once a minute and stop when it fails. A pass SHALL be decided for the caller that asked for the link, and a session for the owner.

#### Scenario: A file withheld during play

- **WHEN** the owner withholds a recording while a person plays it
- **THEN** the running reply stops within a minute, and the next request gets the missing-file answer

### Requirement: One proof runs for each file version

The server SHALL prove a file version against its recorded SHA-256 once. It SHALL remember the result until the file changes or the server restarts. Every request, tab and call SHALL share that proof. It SHALL run outside the request budget. Background proofs SHALL share one of the existing two slots and take turns. A request SHALL NOT hold a slot while it waits for a proof. `download_files` SHALL NOT wait for it.

#### Scenario: Many tabs on a long recording after a restart

- **WHEN** ten tabs open one recording whose proof takes longer than the request budget, and then seek
- **THEN** the server reads the whole file once, and each tab opens the recording and seeks in it

#### Scenario: A picture beside a long recording

- **WHEN** a person opens a picture while the proof of a long recording runs
- **THEN** the picture opens before that proof ends

### Requirement: The page always ends in a state that the person sees

For a released file, the page SHALL show one of three states: opening with the share read, ready, or failed with the reason and `Try again`. A proof SHALL fail at a limit for its wait and for its run. While an evicted original is restored, the page SHALL say so, with the estimate when one exists. It SHALL open the file by itself when it is ready.

#### Scenario: The server is busy

- **WHEN** downloads hold both slots until the wait limit
- **THEN** the page says that the server is busy with other files, and offers `Try again`

#### Scenario: A file that changed on disk

- **WHEN** the bytes of a released file do not match its recorded SHA-256
- **THEN** the page says that the file changed after it was saved, and sends no bytes

### Requirement: The page streams the original with seeking

The server SHALL answer a byte range with the whole range that was asked, from the stored bytes, with no copy on disk. A page reply SHALL NOT take a download slot. An unread reply SHALL end at a limit, and so SHALL the oldest reply when a browser holds too many for one file. The player SHALL then continue when the person resumes.

#### Scenario: A player that was paused for long

- **WHEN** a person resumes a recording after the server has ended the unread reply
- **THEN** the recording plays on from the same moment

### Requirement: The page opens at the moment

The page SHALL show the title, the moment and a download. A recording or video SHALL start at the moment, wait for the person to press play, and continue past the end. The moment SHALL be a control that returns to its start. When the moment lies past the end of the file, the page SHALL say so and start at the beginning.

#### Scenario: A quote on a phone

- **WHEN** a person opens a link with `t=3080-3110` on a phone and presses play
- **THEN** the recording plays from 51:20, and the page shows `51:20 – 51:50`

### Requirement: A PDF opens in the browser's own viewer

For a PDF, the page SHALL name the quoted page in words and offer the download. `Open PDF` SHALL open the original in the browser's own viewer, with the page number in the address. The server SHALL NOT read the PDF's content.

#### Scenario: A table in a report

- **WHEN** a person opens a link with `page=5` and presses `Open PDF`
- **THEN** the viewer gets the address of the original with `#page=5`

### Requirement: A file without a view is offered as a download

When the browser cannot play a recording, a video or an image, the page SHALL say so in one line and offer the download. A file of any other kind SHALL get the download and no view. The server SHALL convert no file.

#### Scenario: A video format that the browser lacks

- **WHEN** a person opens a video that the browser cannot decode
- **THEN** the page says that this browser cannot play the file and offers the download

### Requirement: A stored file never runs as a page

The served content type SHALL come from the file kind, never from the type on the memory page. HTML, SVG and every other kind without a view SHALL be sent only as an attachment. Each byte reply SHALL carry `nosniff` and a content security policy that allows no script.

#### Scenario: A saved web page

- **WHEN** a person with a session opens the byte address of a stored HTML or SVG file
- **THEN** the browser downloads it, and no script in it runs

### Requirement: The page protects itself and its controls work

The page SHALL allow only its own script and style, and images, media and requests from its own origin. No site SHALL be able to frame it. The page and the byte replies SHALL carry `Referrer-Policy: no-referrer`, `Cache-Control: no-store` and `nosniff`. Every control SHALL work under this policy.

#### Scenario: Sign out in a real browser

- **WHEN** the owner presses `Sign out` in Chrome or in a WebKit browser
- **THEN** the server accepts the request, and the page shows `Sign in`

### Requirement: Cloud keeps its download link

On an Evermatter Cloud cell, `download_files` SHALL accept a moment, keep its signed-in download link and state the moment in words. It SHALL NOT offer the page until the web app serves it.

#### Scenario: A quoted minute on Cloud

- **WHEN** an agent on Cloud asks for a recording with a moment
- **THEN** the outcome gives the signed-in download link and names the time to go to

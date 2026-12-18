## ADDED Requirements

### Requirement: The page address names the page and the moment only

A personal server with an HTTPS address SHALL serve the saved-file page at `/open/<page id>`. The id SHALL be the stable id of the memory page that holds the file. The address SHALL hold the moment as `t=<start>-<end>` in seconds or `page=<number>`. It SHALL hold no path, title or file name. The server SHALL resolve the id to the current file at each request.

#### Scenario: A kept address after a rename

- **WHEN** a person keeps the address of a recording, and the recording and its page are then renamed and moved
- **THEN** the same address opens the recording at the same moment

### Requirement: download_files takes a moment

`download_files` SHALL take `start_sec` and `end_sec`, or `pdf_page`, with exactly one page in `pages`. It SHALL refuse a moment with several pages, an end at or before the start, and a moment that the kind of file lacks. Each refusal SHALL name the argument to change. No new tool SHALL be added.

#### Scenario: A quoted minute

- **WHEN** an agent asks for one recording with `start_sec` 3080 and `end_sec` 3110
- **THEN** the reply's link opens the page at that range

#### Scenario: A page number for a recording

- **WHEN** an agent asks for a recording with `pdf_page` 5
- **THEN** the call is refused, and the refusal says to use `start_sec` and `end_sec`

### Requirement: The reply tells the agent to give the person the link

When a page link exists, the `download_files` outcome SHALL lead with a sentence that tells the agent to give the person this link. The sentence SHALL name the file and the moment, when one was given. The reply SHALL hold the link as `link`. It SHALL mark the raw download link as the agent's own fetch, and SHALL say how long the link opens without a sign-in.

#### Scenario: A person asks to hear the quote

- **WHEN** an agent asks for a recording from 3080 to 3110 seconds
- **THEN** the outcome leads with the page link and says that it plays from 51:20 to 51:50

### Requirement: The reply offers a lasting address only when one works

With an owner sign-in configured, the reply SHALL hold `lasting_link`, the page address without a grant, and SHALL say that it needs the owner's sign-in. Without one, the reply SHALL leave it out and say why. Without an HTTPS address or a unique page id, the reply SHALL keep the existing delivery and name what is missing.

#### Scenario: A server without an owner sign-in

- **WHEN** an agent asks for a file on a server with an HTTPS address and no owner sign-in
- **THEN** the reply holds `link`, holds no `lasting_link` and says that later opens need a new link

### Requirement: The first click opens without a sign-in

The link SHALL carry a grant of at most 15 minutes in the URL fragment. The page SHALL exchange it for a pass that opens this file in this browser for 4 hours. The exchange SHALL refuse a grant for other bytes than the file's. The pass SHALL act as the caller that asked for the link. It SHALL end at its end time, at a restart, or when that caller's login ends.

#### Scenario: A long recording on the first click

- **WHEN** a person opens the link within 15 minutes and plays the recording for an hour
- **THEN** play and seeking continue after the grant has expired

#### Scenario: A pass at another file

- **WHEN** a browser with a pass for one file asks for another file
- **THEN** the server answers as for a browser without a pass

### Requirement: The address alone opens nothing

The server SHALL send the same static page for every address. A visitor without a pass or a session SHALL get the same answer for every id, whether the file exists or not. A request that fetches the address without running the page SHALL create no pass, session or sign-in, and SHALL NOT use up the grant.

#### Scenario: A chat app fetches a preview

- **WHEN** a chat app fetches the link for a preview before the person opens it
- **THEN** the preview names no file, and the person's first click still opens the file

#### Scenario: A forwarded address

- **WHEN** another person opens the address after the grant has expired
- **THEN** the page offers the owner's sign-in and shows nothing about the file

### Requirement: The owner signs in once for each browser

Without a pass, the page SHALL offer the existing owner sign-in and return the person to the same address and moment. Only the configured owner SHALL get a browser session. The session SHALL last 90 days from the sign-in, with no renewal. Its cookie SHALL be `HttpOnly`, `Secure` and `SameSite=Strict`, with the path `/open`.

#### Scenario: A kept address after a restart

- **WHEN** the server has restarted and the owner opens a kept address in a browser without a session
- **THEN** the page asks for the sign-in, and then opens the file at its moment
- **AND** another address opens in that browser without a sign-in

#### Scenario: Another account signs in

- **WHEN** a person signs in with an account that is not the owner's
- **THEN** the browser gets no session

### Requirement: A remembered browser can only view

A browser session SHALL open files on this page and nothing else. Every other route SHALL refuse it, as a cookie and as a bearer token. A page route SHALL change nothing except a pass, a sign-in or the browser's own session. A request that changes one of these SHALL carry the server's own `Origin`.

#### Scenario: A stolen session at another route

- **WHEN** a request presents a browser session to `/mcp`, the REST API, `/upload` or `/download`
- **THEN** each route refuses it

#### Scenario: A request from another site

- **WHEN** a page on another site posts to a page route from the owner's browser
- **THEN** the server refuses the request and changes nothing

### Requirement: The owner can end a remembered browser

The owner SHALL be able to end a browser session on the page and with the existing session command. The session list SHALL name it as a browser and show its sign-in time. A change of the configured owner SHALL end it. A reply that still sends SHALL stop within one minute of the end.

#### Scenario: A lost phone

- **WHEN** the owner ends the phone's session from the command line
- **THEN** the next request from that phone gets the signed-out page

### Requirement: An unreadable session store is not a signed-out browser

When the server cannot read the session store, the page SHALL say that it cannot check the sign-in now and SHALL offer a retry. The server SHALL send no file bytes and SHALL NOT end the session.

#### Scenario: The session store is busy

- **WHEN** a remembered browser opens an address while the session store cannot be read
- **THEN** the page offers a retry, and the same session opens the file after the store recovers

### Requirement: A server without an owner sign-in says so

On a server without an owner sign-in, the page SHALL offer no sign-in. After the grant and the pass have ended, it SHALL say that the link has expired. It SHALL tell the person to ask their assistant for a new one.

#### Scenario: An old link on a server without a sign-in

- **WHEN** a person opens a link after its grant has expired on a server without an owner sign-in
- **THEN** the page says that the link has expired and offers no sign-in

### Requirement: A withheld file answers as a missing file

An unknown id, a withheld file, a removed file and an id that names several pages SHALL get one answer. Its status, headers and body SHALL be equal, with a pass and with a session. This SHALL hold for the opening request, the picture of a PDF page, the bytes and the download.

#### Scenario: A withheld recording

- **WHEN** governance withholds a recording from the caller, and the caller opens its address and an unknown id
- **THEN** both answers are equal, with a pass and with a session

### Requirement: Access is checked at each request and during a long reply

The server SHALL check the pass or session and the full release of the file at each open and each byte request. While one reply still sends, it SHALL repeat the check at least once a minute and stop when it fails. A pass SHALL be decided for the caller that asked for the link, and a session for the owner.

#### Scenario: A file withheld during play

- **WHEN** the owner withholds a recording while a person plays it
- **THEN** the running reply stops within a minute, and the next request gets the missing-file answer

#### Scenario: A restricted agent's link

- **WHEN** an agent that may not read a file in full gives a link for it
- **THEN** the call answers as for a missing file and holds no link

### Requirement: The page streams the original with seeking

The server SHALL stream the stored bytes and SHALL answer a byte range with the whole range that was asked. It SHALL make no copy on disk. It SHALL remember the proof of a file version, so that a later request reads only the range that was asked. A page reply SHALL NOT take one of the limited download slots.

#### Scenario: Seeking in a long recording

- **WHEN** a person moves to five places in a long recording that the server has already proven
- **THEN** each request reads only the range that the browser asked for

#### Scenario: A paused player

- **WHEN** three browsers hold paused recordings
- **THEN** an agent's download of another file still starts

### Requirement: The page opens at the moment

The page SHALL show the title, the moment and a download. A recording or video SHALL start at the moment's start, wait for the person to press play, and continue past the end. The moment SHALL be a control that returns to its start. When the moment lies past the end of the file, the page SHALL say so and start at the beginning.

#### Scenario: A quote on a phone

- **WHEN** a person opens a link with `t=3080-3110` on a phone and presses play
- **THEN** the recording plays from 51:20, and the page shows `51:20 – 51:50`

### Requirement: A PDF opens at the quoted page

For a PDF, the page SHALL show a picture of the quoted page and its number. It SHALL offer the previous page, the next page and a link to the original PDF. The server SHALL draw the picture in a child process with a memory and a time limit. When it cannot draw the page, the page SHALL say so and keep the link and the download.

#### Scenario: A table in a report

- **WHEN** a person opens a link with `page=5` on a phone
- **THEN** the page shows page 5 of the PDF

#### Scenario: A damaged PDF

- **WHEN** the PDF reader fails on the file
- **THEN** the page says that the file cannot be shown and offers the download

### Requirement: A file without a view is offered as a download

When the browser cannot play a recording, a video or an image, the page SHALL say so in one line and offer the download. A file of any other kind SHALL get the download and no view. The server SHALL convert no audio, video or image.

#### Scenario: A video format that the browser lacks

- **WHEN** a person opens a video that the browser cannot decode
- **THEN** the page says that this browser cannot play the file and offers the download

### Requirement: A stored file never runs as a page

The server SHALL take the served content type from the file kind, never from the type stored on the memory page. It SHALL send HTML, SVG and every other kind without a view only as an attachment. Each byte reply SHALL carry `nosniff` and a content security policy that sandboxes it.

#### Scenario: A saved web page

- **WHEN** a person with a session opens the byte address of a stored HTML or SVG file
- **THEN** the browser downloads it, and no script in it runs

#### Scenario: HTML under a picture's name

- **WHEN** a stored file is named as a PNG, holds HTML, and its memory page gives the type `text/html`
- **THEN** the server sends it as `image/png` with `nosniff`, and no script in it runs

### Requirement: The page protects itself and leaks nothing

The page SHALL carry a content security policy that allows only its own script and style, and images, media and requests from its own origin. The policy SHALL allow no site to frame the page. The page and the byte replies SHALL carry `Referrer-Policy: no-referrer`, `Cache-Control: no-store` and `nosniff`.

#### Scenario: Another site frames the page

- **WHEN** another site puts the page in a frame
- **THEN** the browser shows nothing in the frame

### Requirement: The page says when a file is not ready

While the server proves a file or restores an evicted original, the page SHALL say which of the two it waits for. It SHALL show the restore estimate when one exists. It SHALL open the file by itself when it is ready. It SHALL NOT present this state as a missing file.

#### Scenario: An evicted recording

- **WHEN** a person opens the address of a recording whose original is evicted
- **THEN** the page says that the file is coming back from storage, and then opens at the moment

### Requirement: Cloud keeps its download link

On an Evermatter Cloud cell, `download_files` SHALL accept a moment, keep its signed-in download link and state the moment in words. It SHALL NOT offer the page until the web app serves it.

#### Scenario: A quoted minute on Cloud

- **WHEN** an agent on Cloud asks for a recording with a moment
- **THEN** the outcome gives the signed-in download link and names the time to go to

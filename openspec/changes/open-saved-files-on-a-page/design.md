## Context

On a personal server, `download_files` returns `<base>/download?grant=<id>`. The grant lives 15 minutes, in the memory of the serving process. The route serves ranges, checks release at each request and always sends the file as an attachment.

These facts shape the design:

- Every memory page can carry a stable id. The id survives a rename or a move, and it resolves to the current path.
- The server already signs the owner in from a browser, to confirm a kept save (`session_oauth._review_route`). It keeps no browser session afterwards.
- `SessionAuthority` can issue a session with a fixed end. It refuses a session made for another audience. `evermatter auth sessions` lists sessions, and `evermatter auth revoke` ends one or all.
- The issuing login check that `/download` uses fails when the agent's access token expires, which can be before the grant does.
- An ordinary original has no recorded proof of its digest. The server therefore reads and hashes the whole file for each request. Each seek costs one request or more.
- At most two originals can be held at once for download, for the whole service.
- Search hits on recordings carry the matched time, and transcript lines carry their start times. Text from a PDF carries a `[page N]` line for each page.

## Goals / Non-Goals

**Goals**

- One tap on a phone or a computer shows the quoted moment.
- The address stays useful, and it alone opens nothing.
- A lost or stolen viewing cookie cannot read other routes or change anything.

**Non-goals**

- Sharing with other people.
- Conversion of audio, video or image formats.
- Editing, search or a list of files on the page.
- The page on Evermatter Cloud.

## Decisions

### D1. The address is `/open/<page id>` and the moment

| File | Address |
|---|---|
| Recording or video | `/open/<page id>?t=3080-3110`, in seconds; the end is optional |
| PDF | `/open/<page id>?page=5` |
| Image or the whole file | `/open/<page id>` |

The page id is the stable id of the memory page that holds the file. The server resolves it to the current file at each request. No table of links is needed.

Rejected:

- A path or a title in the address: it leaks into chat logs and previews, and a rename breaks it.
- A new short id for each link: it needs a stored table, and each lost row is a dead link.
- A signed link with a long life: it works for whoever holds it.

### D2. The grant travels in the fragment

The link is `/open/<page id>?t=3080-3110#<grant id>`. A browser does not send the fragment to the server. `/upload/send` already carries its ticket this way.

The server sends the same static page for every address. The page's script removes the fragment from the address bar and posts the grant id to the server. So a link preview gets a page that names no file, and access logs and referrers never hold the grant.

The grant is not single-use. A mail or chat scanner that runs scripts would use it up before the person taps. Whoever holds the link within 15 minutes can open that one file, as with today's link.

Rejected: the grant in the query, as today. A preview fetch would open the file's title and hold a working grant.

### D3. A grant becomes a pass for one browser and one file

The grant uses the existing signer and link table, with its own delivery audience. `/download` therefore refuses a page grant, and the page refuses a download grant.

For a valid grant, the server gives the browser a pass:

- It is a row in the memory of the serving process and a random value in a cookie.
- It opens one page id, for 4 hours. The file must have the SHA-256 that the grant names.
- It carries the principal of the agent that asked for the link. A restricted agent's link shows only what that agent may read.
- It ends at a restart, at its end time or when the agent's login ends. The check is `origin_login_state`, which outlives the agent's access token.

Four hours cover one sitting with a long recording and its pauses. With only the grant's 15 minutes, a recording would stop in the middle.

Rejected:

- Grant checks at each byte request: play stops when the grant expires.
- A pass that renews itself: an open tab would keep access for days.
- A pass on disk: a restart only costs a sign-in, so the storage has no use.

### D4. The remembered browser uses the existing owner sign-in

The page offers one `Sign in` button. The button posts to the server, which starts the same GitHub sign-in as the kept-save confirmation. The transaction holds the page id and the moment, so the person returns to the same address and no free return address exists. Only the configured owner gets a session. A preview never starts a sign-in, because a button press starts it.

The session is a normal row in the existing store, from `SessionAuthority.issue_expiring`, with these properties:

| Property | Value | Reason |
|---|---|---|
| Audience | `<base>/open` | Every other route refuses it without new code |
| Life | 90 days, fixed | One sign-in a season; a lost phone does not stay signed in for ever |
| Refresh token | None | Nothing can extend it |
| Cookie | `__Secure-` name, `Path=/open`, `HttpOnly`, `Secure`, `SameSite=Strict` | Scripts cannot read it, and other routes and other sites never carry it |

`Strict` works here. The static page needs no cookie, and its own requests come from the same site. A browser probe confirmed this for a link from another site and for the return from a sign-in on another site.

**CSRF position.** Other sites cannot send the cookie. The three posts (`pass`, `sign-in`, `forget`) also need an `Origin` equal to the server's own address. All other page routes only read. No token field is needed.

**End.** The owner has three ways:

- `Forget this browser` on the page.
- `evermatter auth revoke <id>`. The list names these sessions as browsers, with their sign-in time. `--all` also ends the agents' sessions.
- A change of the configured owner account.

If the session store cannot be read, the page says that the server cannot check the sign-in now. It never treats this state as signed in or as signed out.

Rejected:

- The agent's MCP session in a cookie: it can write and call every tool.
- A signed cookie without a stored row: the owner could not end one browser.
- `Path=/` with the `__Host-` prefix: the cookie would go to every route.
- A new login system or password: a second secret for the same person.

### D5. An install without an owner sign-in

| Install | First click | Later |
|---|---|---|
| HTTPS address and owner sign-in | Opens | Asks for the sign-in once |
| HTTPS address, no owner sign-in | Opens | `This link has expired. Ask your assistant for a new one.` |
| No HTTPS address | No page link | The reply keeps today's delivery and says why |

Without an owner sign-in, the reply leaves out the lasting address and tells the agent why. A page on the local listener is left out: that listener refuses browsers by contract, and the file is already in the person's folder on that computer.

### D6. One check for each request, as the right caller

At each open and each byte request, the server does these steps in order:

1. Find the browser's session or, without one, its pass.
2. Resolve the page id to the current file.
3. Decide release for the caller, at full disclosure: the agent for a pass, the owner for a session.
4. Read the bytes from the held file.

A reply that still sends after a minute repeats steps 1 to 3, at most once a minute, and stops when one fails. A browser can keep one reply open for a whole recording, so a check at its start alone would not stop it.

An unknown id, a withheld file, a removed file and an id on two pages get one answer. Its status, headers and body are equal. A visitor without a pass or session gets the sign-in state for every id, so the page confirms nothing to them.

Where governance applies, each request writes a disclosure receipt, as `/download` does today.

### D7. Ranges are answered as asked, and a digest is proven once

The byte route streams the range that the browser asks for, in chunks, from the held file. It makes no copy on disk. It takes neither of the two download slots, so a paused player cannot block a download. A paused reply costs one open file and no thread.

The server keeps the proven digest of each exact file version in memory, for a bounded number of files. The version is the file's identity, size and change times, which the held-file reader already compares. The agent's call already reads the whole file to prove it. So the first click and each seek read only their own range. After a restart, the first open reads the file once. The page shows `Opening the file…` meanwhile, and the person's browser asks again until the proof is ready.

Rejected:

- A cut of each open-ended range into small replies. It would re-check release more often and hold nothing open. In a probe, Chrome accepted it, but a WebKit build could no longer seek in a long recording.
- No digest proof: a file that changed on disk would play under a quote from the old one.
- A proxy cache or a transcoded copy: disk cost for each file, and a second copy to govern.

### D8. What the page shows

The page holds the title, the player or picture, the moment and `Download`. The moment is a button, such as `51:20 – 51:50`, that jumps back to its start. The player starts at the moment, waits for the person to press play, and continues past the end.

A PDF shows as a picture of the quoted page, with `Previous`, `Next` and `Open PDF`. The server draws that page in the existing bounded PDF reader: a child process with a memory and time limit. `Open PDF` opens the original in the browser's own viewer at that page. This design assumes that phone browsers do not reliably show a PDF inside a page, or open one at a page number. No phone was tested for it. The picture gives a phone and a computer the same result.

Rejected for PDF:

- The browser's viewer in a frame. A probe opened the right page in Chrome on a computer. If task 4.3 shows that phones do the same, the frame can replace the picture.
- A bundled PDF viewer script: a large dependency on this origin that needs its own security updates.

The transcript lines around the moment do not appear. The agent quotes the words in the chat, and the page is there to check them against the recording. A transcript is machine text with its own errors and its own release decision.

All texts on the page:

| State | Text | Action |
|---|---|---|
| Signed out | `Sign in to open this file.` | `Sign in` |
| Expired, no owner sign-in | `This link has expired. Ask your assistant for a new one.` | |
| Missing or withheld | `This file is not available.` | |
| Digest proof | `Opening the file…` | |
| Evicted original | `Getting the file back from storage.` and the estimate, when one exists | |
| Not playable | `This browser cannot play this file.` | `Download` |
| No view for this type | `This file cannot be shown here.` | `Download` |
| Moment past the end | `The recording ends before 51:20.` | |
| Sign-in check failed | `Cannot check your sign-in now.` | `Try again` |
| Network failure | `Cannot reach the server.` | `Try again` |
| Forgotten | `This browser is forgotten.` | `Sign in` |

### D9. Formats, and files that could run as a page

The kind comes from the existing file-kind registry (`media_types`), not from a new list. The kinds `audio`, `video` and `image` go to the browser's own player. If that player reports an error, the page says so and offers the download. A `pdf` follows D8. Every other kind, HTML and SVG included, has no view: the server sends it only as an attachment.

The served content type comes from the file kind, never from the type stored on the page. The byte replies carry these headers:

- `X-Content-Type-Options: nosniff`.
- `Content-Security-Policy: default-src 'none'; sandbox`. Chrome still plays media and opens a PDF with this policy.

The page itself carries:

- A policy that allows its own script and style by hash, and images, media and requests from its own origin. It allows no frame around it, no form target and no base address.
- `Referrer-Policy: no-referrer`, `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

### D10. The agent's call

`download_files` takes `start_sec` and `end_sec`, the names that `read_media` already uses, or `pdf_page`. A moment needs exactly one page in `pages`. A wrong combination is refused with the argument to change.

The agent has the moment from its evidence: the matched time on a search hit, a time on a transcript line, or the `[page N]` line in PDF text. If it has none, it leaves the moment out. It must not invent one.

The reply has three new parts:

- The outcome leads with a sentence for the person, such as `Give the person this link. It plays "Weekly call" from 51:20 to 51:50: <link>`.
- `link` holds that link. The Cloud reply uses this name already.
- `lasting_link` holds the address without the grant, for a note. It needs the owner's sign-in.

The raw link stays under `deliveries`, marked as the agent's own fetch. The size and SHA-256 stay in the outcome, because the active change `route-attachments-on-upload` requires them there. The tool description says first that the call gives a person a link that plays or shows a saved file at a moment.

Rejected:

- A link on each search hit: it would create a grant for files that nobody opens.
- A new tool: the choice between two similar tools is itself a source of errors.

### D11. Removed and renamed files

| Event | Open page | Kept address |
|---|---|---|
| File or page renamed or moved | Continues; the next request finds the new place | Opens |
| File replaced with other bytes | A pass ends; a session shows the new file after a reload, if the page records it | Opens the file that the page now records |
| File changed on disk without a record | `This file is not available.` | The same |
| File or page removed, or in the trash | Stops at the next request with `This file is not available.` | The same text |
| Restored with the same id | Opens after a reload | Opens |
| Page superseded | Continues | Opens the old page's file |
| Same id on two pages | `This file is not available.` | The same, until one id changes |
| Original evicted to a store | Waits for the restore | Waits for the restore |
| Server address changed | Stops | Dead; the id still finds the page through an agent |

A page without an id gets no page link. The reply keeps today's delivery and names the existing command that adds ids.

## Evermatter Cloud, later

The address shape and the agent's call do not change. The web app serves `<app origin>/open/<page id>?t=3080-3110`, and the app's own sign-in replaces the grant, the pass and the browser session. Cloud needs:

1. A signed-in route in the web app that serves the same static page.
2. A gateway ticket that names a page id. Today's ticket names a path, and the cell must resolve the id at each request.
3. `link` in the cell's reply set to the new address, instead of the download route with a path.
4. A check that a ranged request for an evicted recording waits and then plays. Cloud already serves one range for each request.

Until then, the Cloud reply keeps its download link and states the moment in words.

## Risks / Trade-offs

- [A person forwards the link within 15 minutes] → It opens one file, as today. The reply names the 15 minutes.
- [Chat apps open links in their own browser, with separate cookies] → The sign-in is remembered for each app. The first click does not need it.
- [A chat client removes the fragment] → The page asks for the sign-in. Nothing leaks.
- [A phone browser differs from the tested engines] → The browser check uses two engines at phone width. One tap on a real phone closes the change.
- [A hostile PDF] → The page is drawn in a child process with limits. A failure shows `This file cannot be shown here.` with the download.
- [An install without the media extra cannot draw a PDF page] → The page gives `Open PDF` and the page number.
- [The first open of a very large file after a restart waits for the digest] → The page says so. Each later request in that process is quick.

Old debt, reported and not changed here: two slow downloads on `/download` still block a third. That route gains the remembered digest, because it holds files through the same code.

## Migration Plan

The change adds routes and optional arguments. It changes no stored data. Rollback is the previous release: kept addresses then answer 404, and the browser sessions expire unused.

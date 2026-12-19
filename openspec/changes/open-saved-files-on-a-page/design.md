## Context

On a personal server, `download_files` returns `<base>/download?grant=<id>`. The grant lives 15 minutes, in the memory of the serving process. The route always sends the file as an attachment.

These facts shape the design:

- Every memory page can carry a stable id, which survives a rename and resolves to the current path.
- The server already signs the owner in from a browser, to confirm a kept save (`session_oauth._review_route`). It keeps no browser session afterwards.
- The server hashes a whole original for each request, within a budget of 50 seconds. A larger file fails as if it were missing. Two slots bound this work, and a download keeps its slot until its last byte.
- Search hits on recordings carry the matched time. PDF text carries a `[page N]` line for each page.

## Goals / Non-Goals

**Goals.** One tap on a phone or a computer shows the quoted moment. The address stays useful, and alone it opens nothing. A stolen viewing cookie reads no other route and changes nothing.

**Non-goals.** Sharing, conversion of formats, editing, search, a list of files, and the page on Evermatter Cloud. A picture of a PDF page is its own step, if a real phone shows that its viewer misses the page.

## Decisions

### D1. The address is `/open/<page id>` and the moment

| File | Address |
|---|---|
| Recording or video | `/open/<page id>?t=3080-3110`, in seconds; the end is optional |
| PDF | `/open/<page id>?page=5` |
| Image or the whole file | `/open/<page id>` |

The page id is the stable id of the memory page that holds the file. The server resolves it at each request, so no table of links is needed.

Rejected: a path or title, which leaks and breaks on a rename; a signed link with a long life, which works for whoever holds it.

### D2. The grant travels in the fragment

The link is `/open/<page id>?t=3080-3110#<grant id>`. A browser does not send the fragment to the server. `/upload/send` already carries its ticket this way.

The server sends the same static page for every address. Its script removes the fragment and posts the grant id. So previews, access logs and referrers never hold the file's name or the grant.

The grant is not single-use, because a scanner in a chat app would use it up first. The reply states the exposure in these words: `Anyone who opens this link within 15 minutes can view and download this one file for up to 4 hours.`

### D3. A pass opens one file in one browser

The grant uses the existing signer and link table, with its own audience, so it does not work at `/download`. For a valid grant the browser gets a pass: a row in the server's memory and a random value in a cookie.

- **One cookie for each page.** Its `Path` is `/open/<page id>`. Two open files never share or replace a pass.
- **One file, 4 hours.** The file must have the SHA-256 that the grant names. No reply outlives the pass.
- **The caller is the agent that asked.** The pass ends when that agent's login ends (`origin_login_state`), and at a restart.
- **A new grant for the same page extends the pass** in that browser, and takes over its caller.
- **Bounds.** One grant gives passes to at most 20 browsers, so one link cannot fill the table. The server holds 4,096 passes, far above real use, and past that drops the one that ends first.

Rejected: the grant's 15 minutes as the limit, which stops a long recording in the middle.

### D4. The remembered browser uses the existing owner sign-in

`Sign in` is an ordinary link to `GET /open/<page id>/sign-in`. `_review_route` redirects to GitHub and sets a cookie that binds the state to this browser (`session_oauth.py:495`). Only a navigation can follow that redirect; the page's policy blocks a form or a script request there. The cookie holds several sign-ins, so two tabs can sign in at once.

The stored state holds the page id and the moment, so no free return address exists. Only the configured owner gets a session, from `SessionAuthority.issue_expiring`:

| Property | Value | Reason |
|---|---|---|
| Audience | `<base>/open` | Every other route refuses it without new code |
| Life | 90 days, fixed, no refresh token | A lost phone does not stay signed in for ever |
| Cookie | `__Secure-` name, `Path=/open`, `HttpOnly`, `Secure`, `SameSite=Strict` | No script, other route or other site gets it |
| Check | Against the store, with no stale cache | An ended session stops at the next request |

**Cross-site requests.** The grant exchange and `Sign out` are posts from the page's script and need the server's own `Origin`. They use `fetch` in its default mode. In a probe, WebKit sent `Origin: null` for `mode: 'same-origin'` under `no-referrer`, which the check would refuse. Another site can start a sign-in, but only the owner can finish it, in the owner's own browser.

**End.** `Sign out` ends the session for every file in this browser, and this file's pass. A pass for another file lasts until its own end. `evermatter auth revoke` and a change of the owner account also end the session. The existing sweep runs at each sign-in and removes ended records once their 90 days are over; `Sign out` removes its record at once.

Rejected: the agent's MCP session in a cookie, which can write; a signed cookie without a row, which the owner cannot end.

### D5. Installs

| Install | First click | Later |
|---|---|---|
| HTTPS address and owner sign-in | Opens | Asks for the sign-in |
| HTTPS address, no owner sign-in | Opens | Says that sign-in is not set up |
| No HTTPS address | No page link | The reply keeps today's delivery and says why |

### D6. One check for each request, as the right caller

At each open and each byte request, the server finds the session or the pass and resolves the id. It decides full release for that caller, and reads from the held file. A reply that still sends repeats the check once a minute.

An unknown id, a withheld file, a removed file and an id on two memory pages get one equal answer. Before the proof of D7 is ready, the recorded digest decides release, and the proven bytes decide again. So a withheld file never shows a waiting state.

Where governance applies, the first opening writes one receipt before any byte leaves. It covers the later requests of that pass, or of that session for 4 hours. They decide release without a new receipt (`record=False`).

### D7. One proof for each file version

A proof reads the whole file once and compares its SHA-256 with the recorded one. It runs in the background, outside the request budget.

- **Shared.** Every tab, the agent's call, `/download` and the excerpt use the same proof. The server remembers it until the file changes or the server restarts. It sits behind `media_store.cached_sha256`, which the download, the release check and the previews already ask.
- **Bounded.** One background proof runs at a time, in one of the two slots, so it never blocks both. It waits at most 2 minutes for its turn.
- **It always ends.** It fails when the disk gives no data for a minute, or after 30 minutes. The page reads this from the progress, so a stuck disk also shows as failed.

`download_files` starts the proof and does not wait. It takes the digest and size from the memory page, as the excerpt link does today. `/download` waits for the proof within its own budget, and then answers `ORIGINAL_BUSY`, not "unavailable".

Rejected: no proof, which plays changed bytes under an old quote.

### D8. Byte replies

The server answers the range that the browser asks for, in chunks, from the held file. It makes no copy and takes no slot. With small replies instead, a WebKit build could no longer seek.

A browser keeps at most 6 replies open for one file; a new one ends the oldest. A reply that the browser does not read for 2 minutes ends, and the player asks again on resume. Chrome did so by itself in a probe. The WebKit build crashed with and without this limit, so task 1.1 checks it on a phone. If a player reports an error, the page loads the file once more at the same time.

### D9. What the page shows

The page holds the title, the player or picture, the moment, `Download` and, for a session, `Sign out`. A PDF shows `Page 5` and `Open PDF`, a link to the original at `#page=5`. The transcript does not appear: the page is there to check the agent's quote against the recording.

| State | Text | Action |
|---|---|---|
| Signed out | `Sign in to open this file.` | `Sign in` |
| No owner sign-in | `This link no longer opens. Sign-in is not set up on this server. Ask your assistant for a new link.` | |
| Not available | `This file is not available.` | |
| Opening | `Opening the file… 40%` | |
| Evicted original | `Getting the file back from storage.` and the estimate | |
| Failed | `The server is busy with other files.`, `The file could not be read.` or `The file changed after it was saved.` | `Try again` |
| Not playable | `This browser cannot play this file.` | `Download` |
| No view for this type | `This file cannot be shown here.` | `Download` |
| Moment past the end | `The recording ends before 51:20.` | |
| Sign-in check failed | `Cannot check your sign-in now.` | `Try again` |
| Network failure | `Cannot reach the server.` | `Try again` |
| Refused or late sign-in | `Sign-in did not work. Open the link again and use the owner's account.` | |

### D10. Formats, and files that could run as a page

The kind comes from the existing registry (`media_types`), and the content type from the kind. `audio`, `video`, `image` and `pdf` use the browser's own player or viewer. Every other kind, HTML and SVG included, is only an attachment.

- **Byte replies** carry `nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`. Chrome plays media and opens a PDF at its page with this policy. If a phone's PDF viewer refuses it, PDF replies drop `sandbox`.
- **The page** allows its own script and style by hash, and images, media and requests from its own origin. It allows no frame, form target or base address.
- **Both** carry `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.

### D11. The agent's call

`download_files` takes `start_sec` and `end_sec`, as `read_media` does, or `pdf_page`. The agent takes the moment from its evidence and leaves it out when it has none.

The outcome leads with a sentence that the agent can repeat: `The recording opens at 51:20 on your own device: <link>`. The exposure sentence of D2, the size and the SHA-256 follow. `link` holds the link, and `lasting_link` the address without the grant, for a note. The raw link stays under `deliveries`, for the agent's own fetch.

`read_media` offers the same page link where it offers a person a link today: the audio excerpt and the image's original. Its excerpt stays for the agent's own listening. `audio-moments` and the shipped media skill still send the person the excerpt, so this change corrects both.

Rejected: a link on each search hit, which makes grants that nobody opens; a new tool beside a similar one.

### D12. Removed and renamed files

| Event | Open page | Kept address |
|---|---|---|
| Renamed or moved | Continues | Opens |
| Replaced, and the memory page records it | A pass ends; a session shows the new file after a reload | Opens the new file |
| Changed on disk without a record | `The file changed after it was saved.` | The same |
| Removed, in the trash, or its id on two memory pages | `This file is not available.` | The same, until restored or fixed |
| Superseded memory page | Continues | Opens the old page's file |
| Evicted to a store | Waits for the restore | Waits for the restore |
| Server address changed | Stops | Dead; the id still finds the page through an agent |

A memory page without an id gets no link. The reply names the existing command that adds ids.

## Evermatter Cloud, later

The address and the agent's call do not change. The app's own sign-in replaces the grant, the pass and the browser session. Cloud needs:

1. A signed-in route in the web app that serves the same static page.
2. A gateway ticket that names a page id instead of a path. The cell resolves the id at each request.
3. `link` in the cell's reply set to the new address.
4. A check that a ranged request for an evicted recording waits and then plays.

## Risks / Trade-offs

- [A person forwards the link within 15 minutes] → The other person can view and keep that one file. The reply says so.
- [Chat apps open links in their own browser] → Each app needs its own sign-in later. The first click does not.
- [A phone differs from the tested engines] → A probe page on real phones comes first, and the release waits for it. The WebKit build downloaded the PDF instead of showing it.

Old debt, not changed here: two slow downloads on `/download` still block a third. `governance/companions.py:73` can hash a file from a mail or an archive outside the two slots. The page never does, because it passes its own proof.

## Migration Plan

The change adds routes and optional arguments, and changes no stored data. After a rollback, kept addresses answer 404 and the browser sessions expire unused.

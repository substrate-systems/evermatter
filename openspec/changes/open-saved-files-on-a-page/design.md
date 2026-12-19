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

**End.** `Sign out` ends the session for every file in this browser, and this file's pass. A pass for another file lasts until its own end, and the page says so. `evermatter auth revoke` and a change of the owner account also end the session. The existing sweep runs at each sign-in and removes ended records once their 90 days are over; `Sign out` removes its record at once.

Rejected: the agent's MCP session in a cookie, which can write; a signed cookie without a row, which the owner cannot end.

### D5. Installs

"Owner sign-in" means the optional owner binding, `EVERMATTER_OWNER_OAUTH_SUBJECT`. A server with GitHub sign-in but without this setting has no owner sign-in.

| Install | First click | Later |
|---|---|---|
| HTTPS address and owner sign-in | Opens | Asks for the sign-in |
| HTTPS address, no owner sign-in | Opens | Says that sign-in is not set up |
| No HTTPS address | No page link | The reply keeps today's delivery and says why |

### D6. One check for each request, as the right caller

At each open and each byte request, the server finds the session or the pass and resolves the id. It decides full release for that caller, and reads from the held file. A reply that still sends repeats the check once a minute.

An unknown id, a withheld file, a removed file and an id on two memory pages get one equal answer. Before the proof of D7 is ready, the recorded digest decides release, and the proven bytes decide again. So a withheld file never shows a waiting state. An evicted file is decided as in D11.

Where governance applies, the first opening writes one receipt before any byte leaves. It covers the later requests of that pass, or of that session for 4 hours. They decide release without a new receipt (`record=False`).

### D7. One proof for each file version

A proof reads the whole file once and compares its SHA-256 with the recorded one. It runs in the background, outside the request budget.

- **Shared.** Every tab, the agent's call, `/download` and the excerpt use the same proof. The server remembers it until the file changes or the server restarts. It sits behind `media_store.cached_sha256`, which the download, the release check and the previews already ask.
- **Bounded.** One background reader makes all proofs, in one of the two slots, so it never blocks both.
- **In turns.** The reader takes 64 MiB of each open file in turn. So a picture does not wait for a long recording to end. Up to 8 files take turns. A further file, or a reader without a slot, waits at most 2 minutes.
- **It always ends.** It fails when the disk gives no data for a minute, or after 30 minutes of its own turns. The page reads this from the progress, so a stuck disk also shows as failed.

Turns cost one open file and one small hash state for each file, and one shared read buffer. The disk still reads one file at a time and no byte twice. A long proof takes longer while others share the reader, and its page shows the share read.

`download_files` starts the proof and does not wait. `/download` and the excerpt fetch wait for the proof within their own budget, and only then take a slot. So two downloads cannot hold both slots while the reader needs one. Without a proof in time they answer `ORIGINAL_BUSY` and `EXCERPT_BUSY`, not "unavailable".

Rejected: no proof, which plays changed bytes under an old quote. A second slot for proofs, which could then block every download. One proof after another with the wait shown, which is honest but makes a small picture wait for minutes.

### D8. Byte replies

The server answers the range that the browser asks for, in chunks, from the held file. It makes no copy and takes no slot. With small replies instead, a WebKit build could no longer seek.

A browser keeps at most 6 replies open for one file; a new one ends the oldest. A reply that the browser does not read for 2 minutes ends, and the player asks again on resume. Chrome did so by itself in a probe. The WebKit build crashed with and without this limit, so the phone probe of D13 tests this cut. If a player reports an error, the page loads the file once more at the same time. Once the file plays again, a later error gets its own new try.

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
| After `Sign out` | `Signed out. Other files that you opened from a link stay open for up to 4 hours.` | `Sign in` |
| Refused or late sign-in | `Sign-in did not work. Open the link again and use the owner's account.` | |

### D10. Formats, and files that could run as a page

The kind comes from the existing registry (`media_types`), and the content type from the kind. `audio`, `video`, `image` and `pdf` use the browser's own player or viewer. Every other kind, HTML and SVG included, is only an attachment.

- **Byte replies** carry `nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`. Chrome plays media and opens a PDF at its page with this policy.
- **The page** allows its own script and style by hash, and images, media and requests from its own origin. It allows no frame, form target or base address.
- **Both** carry `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.

### D11. The agent's call

`download_files` takes `start_sec` and `end_sec`, as `read_media` does, or `pdf_page`. The agent takes the moment from its evidence and leaves it out when it has none.

The outcome leads with a sentence that the agent can repeat: `The recording opens at 51:20 on your own device: <link>`. The exposure sentence of D2, the size and the SHA-256 follow. `link` holds the link, and `lasting_link` the address without the grant, for a note. The raw link stays under `deliveries`, for the agent's own fetch.

`read_media` offers the same page link where it offers a person a link today: the audio excerpt and the image's original. Its excerpt stays for the agent's own listening. Each of these replies carries the exposure sentence too. The audio reply also says that the link opens the whole recording, because today's excerpt link holds at most 60 seconds. `audio-moments` and the shipped media skill still send the person the excerpt, so this change corrects both.

**One function gives every access check its digest.** Some checks need the SHA-256 of a file. They are for a rule that the path cannot decide, such as a rule by tag, for a protected original, and for a caller with an authorization session. `companions.prove_original` gives the digest from the first of these:

1. The file that this request already holds or has proven, in the scope of `request_byte_proofs`.
2. The digest that the server remembers for this exact version of the file (D7).
3. A hash that reads the file in chunks. The server then remembers it too.

For an evicted original, the stored record gives the size and the digest, and the check fetches nothing. No access check holds a whole original in memory.

Today the checks read the file themselves: `companions._read_artifact`, `raw_protection` and the digest reads in `governance/egress.py`. Under any rule, `egress._decide_path` also calls an evicted file missing. This change makes all of them ask the one function. In `invoke_command`, the scope already covers a call and its reply filter, so the filter reads nothing again. The HTTP routes have no such scope; they pass the file that they hold.

**The recorded digest alone never releases content.** It cannot show that bytes changed. So only a request that sends nothing of the file before the proof of D7 may hold its open file with that digest. These are `download_files`, the page, a download by grant and the excerpt fetch. `read_media` sends content from the file, so its check needs a proven digest.

**A reply promises only a file that can open.** One function makes the page link for `download_files`, the audio reply and the image replies. It opens the original where it lies, compares its size with the recorded size, and decides release. Making the link reads no byte of the file. For a missing, cut-short or withheld file, `download_files` gives today's one refusal. `read_media` keeps its result, gives no link and says why. The same holds when the proof of this version has already failed.

**An evicted original first has to come back.** After release, `media_restore.answer` checks what it can without a transfer, and starts the restore in the background. These checks do not ask a network store. So the outcome says: `The recording first has to come back from storage, which can fail. Then it opens at 51:20:` and the link, with the estimate when one exists. The page shows a restore that fails. When the checks refuse, for example because the disk has no room, the reply gives no link and the reason.

Rejected: a link on each search hit, which makes grants that nobody opens; a new tool beside a similar one; a link from the record alone, which promises a file that is gone; a full hash in `download_files`, which fails for a long recording.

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

### D13. What a phone must show before the build

No test engine here is a phone. So task 1.1 runs a probe with the real mechanism before D2 to D4, D8 and D10 are built. Only the proof of D7 does not depend on a phone.

**How a phone reaches it.** The probe is a small server outside the repository, with made-up files and its own port. A temporary HTTPS tunnel gives it an address. A second temporary address, on another site, stands in for GitHub. The live service, its tunnel and its GitHub app do not change.

**What the person does.** The person taps one link in a chat app, on an iPhone and on an Android phone. The probe page then runs each step by itself, with a long muted video:

1. Exchange the grant from the fragment for the cookie.
2. Play, seek, and read ranges that need the cookie.
3. Pause until the server cuts the unread reply, and resume. The probe cuts after seconds, so that the person need not wait.
4. Lose the pass, follow the sign-in link to the other site and back, and play again.
5. Open a PDF at page 5. The person says which page number is on the screen.

The probe also runs the fallbacks below in the same visit, so one tap decides each row. Its server records every step.

| The phone shows | Then |
|---|---|
| The player leaves out the cookie | The player's address carries a random value, as described below |
| The browser keeps no cookie at all | The first click plays through that value. A reload needs a new link, and the docs say so |
| The fragment does not arrive | The grant moves to the query as `grant=`, which the access log already removes. The page's script removes it from the address |
| The player does not resume after the cut | The page loads the file again at the same time when the person presses play |
| The sign-in does not return to the page, or its cookie is lost | Section 5 is not built, and the design returns to review |
| The PDF viewer refuses `sandbox` | PDF replies drop `sandbox` |
| The PDF is saved, or opens at its first page | Nothing changes: the page names `Page 5` in words |
| Neither way plays and seeks | Sections 3 to 5 are not built, and the design returns to review |
| The probe stops before its end | The probe runs again. A step without a result counts as not shown |

**D3 and D4 when the player leaves out the cookie.** The page's own requests keep the cookie. The exchange also gives the page a random value for the bytes of this one file, and the player's address carries it as `grant=`. It ends with the pass. A page that a session opens gets such a pass too, for this file and at most 4 hours. Each byte request then checks the session as well, so `Sign out` and `evermatter auth revoke` still end it.

This is not the default, because a person who copies the player's address can play that file until the pass ends. The exposure sentence of D2 then gets a second one: `So can anyone who copies the player's address from the open page.` Rejected: a service worker, which browsers inside chat apps can lack; the whole file in the page's memory, which fails for a long video.

After the release, task 7.4 opens the real page on a phone. The change is not done before that. At least one phone has to finish the probe before the build. The other kind of phone stays unproven if nobody could test it, and the docs say so.

## Evermatter Cloud, later

The address and the agent's call do not change. The app's own sign-in replaces the grant, the pass and the browser session. Cloud needs:

1. A signed-in route in the web app that serves the same static page.
2. A gateway ticket that names a page id instead of a path. The cell resolves the id at each request.
3. `link` in the cell's reply set to the new address.
4. A check that a ranged request for an evicted recording waits and then plays.

## Risks / Trade-offs

- [A person forwards the link within 15 minutes] → The other person can view and keep that one file. The reply says so.
- [Chat apps open links in their own browser] → Each app needs its own sign-in later. The first click does not.
- [A phone differs from the tested engines] → The probe of D13 comes before the build, and each result has an answer. The WebKit build downloaded the PDF instead of showing it.
- [A file has the recorded size but changed bytes] → Only the proof can see this, so the call still gives a link. The page then says that the file changed, and sends no byte.
- [A restore fails after the reply] → The reply said that it can fail. The page says that the file could not be read and offers `Try again`, which starts a new restore.
- [An access check has to hash a long file] → The call waits for one read in chunks, once for each version. A frame of a video needs the digest of its video.

Old debt, not changed here: two slow downloads on `/download` still block a third. A hash for an access check runs outside the two slots, as the whole-file read does today. `/download` with a bearer credential still reads the file that it sends into memory (`server_transfer.py:3406`); it gives no page link. The approval of a withheld file still reads it whole (`governance/tokens.py:149`).

## Migration Plan

The change adds routes and optional arguments, and changes no stored data. After a rollback, kept addresses answer 404 and the browser sessions expire unused.

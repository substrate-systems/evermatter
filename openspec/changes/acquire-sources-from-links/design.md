# Design

## Context

`save_source` keeps an original that the caller sends as `content` or `files`. The service never fetches `url`. The only link fetcher is `evermatter save <link>`, which runs on the person's device (change `add-link-capture`). Agents in hosted chat apps cannot run it.

The personal server has public network access and a hardened fetcher in `client_artifacts.py`. It validates the URL, resolves only global addresses, pins the connection to the resolved address and re-validates each redirect, up to `MAX_REDIRECTS` (3). A Cloud cell has no public egress. It fetches attachments through the artifact broker in the gateway namespace, with a gateway-signed grant that lasts 60 seconds and covers the handles of one tool call.

Load target: 10,000 tenants with one cell each.

## Goals and non-goals

Goals:

- One call takes a link to a public web page, a document or a podcast episode and returns a stored Source or a ref to its outcome.
- The same call works on a personal server and on Cloud.
- The route policy lives in a pack and the service enforces it.

Non-goals:

- Social video and audio. The service does not run a media downloader.
- Pages that render only with JavaScript.
- Searching for a link. The agent finds the link with its own web search.
- Content behind a login, a paywall or a bot check.
- The existing `files` handle path. It fetches file handles that the caller supplies, and this change's route policy does not apply to it.

## Decisions

### D1. The operation is `save_source(title, url)` without content, files or options

A call fetches the link when all of these hold:

1. `url` is present.
2. `content` is absent, or empty after whitespace is stripped.
3. `files` is absent or an empty list.
4. `options` is absent or empty.

A JSON `null` counts as absent for each field. The gateway and the cell apply these readings identically. The gateway signs a `url` up to 8192 characters; the cell's bound is deliberately lower, and a `url` over 2048 characters is refused with "shorten the address (remove tracking parameters) or save the text with content" before any grant matters.

The call may also carry the top-level `title`, `source_kind`, `domain`, `projects`, `tags`, `why` and `sensitivity`. `source_kind` is optional; the route's default kind applies (D7). A call with `url`, no `content` and non-empty `options` keeps today's behaviour.

Such a call is refused today with `INVALID_SOURCE: content is empty`, so no working call changes meaning. A new tool would cost about 600 bytes of tool text and give the agent two save tools to choose between.

The service refuses an `http://` URL with "use the https address". It refuses a value that is not a URL with the next step: "Give the item's web address; find it with your own web search first."

### D2. One round trip when possible, one follow-up otherwise

1. The call validates the URL and selects a route (D4).
2. It runs the duplicate check (D3).
3. It enqueues one job for each canonical URL in each vault. A repeat call joins the open job.
4. It waits up to 10 seconds, inside the request budget.
5. It returns the capture result, or `evermatter://acquisition/<id>` with the state `still_working`.

The 10-second wait fits the call. Attachment fetches already run inside the call against the 50-second request budget. Ten seconds leaves room for the rest of the call and covers most pages.

`read_page(ref)` is the only follow-up. It returns the current outcome at once and never waits. The outcome set is closed:

| Outcome | Meaning |
|---|---|
| `saved` | The original is stored. The reply gives the Source ref and the text state. |
| `saved_link_only` | The link and the note are stored, without the content. The reply gives the reason. |
| `already_saved` | A Source that holds the content exists. The reply gives its ref. |
| `still_working` | The job runs. The reply gives the ref. |
| `refused` | The policy or the input stops the fetch. The reply names the fix. |
| `failed` | The fetch failed. The reply names the fix. |
| `unclassified` | The fetch failed for a reason the service cannot name. The reply carries diagnostics. |

The `refused` outcome covers a policy or fetch refusal. Bad input is refused earlier, as the call's own tool error before any job starts — `URL_TOO_LONG`, `INVALID_URL`, `INVALID_DOCUMENT_FORM` and `EPISODE_KIND_RESERVED` each name what to change.

Every `saved` reply reports `text`:

- `ready`: the Source's text is stored.
- `pending`: an engine extracts the text later.
- `none`: no engine will extract it, for example on a Cloud cell without the `documents` or `speech` engine.

An agent can therefore never report a link-only save as the content, nor a stored file as searchable text.

### D3. The duplicate check counts only Sources that hold the content

The check uses `sources.by_url`, which gains a `holds_content` flag for this.

A Source holds the content when one of these is true:

- it keeps an original file;
- its `document_form` has the attribute `holds_work_text` set to true.

A Source with no form does not hold the content.

The `document-forms` pack gains the closed boolean attribute `holds_work_text`. It is true for `full-text` and false for every other shipped form; the pack has no `rendered-extract` form. The attribute is pack-only, as `reserved_path` is in `source-kinds`. A form that a vault adds therefore holds no work text, and auto-registration of new forms still needs no review. `src/evermatter/document_forms.py` declares the registry's fields and its entry check, so it gains the attribute and its type check. An abstract saved with a URL therefore does not stop a fetch of the PDF at that URL.

Every link-only save files with the `document_form` `citation-record`, from this change and from the link-only path of `evermatter save`. The link-only rule of `evermatter save` lives in `link-capture`. A page with no main text files a link-only Source and keeps no HTML.

A Source that does not hold the content does not stop a fetch. When a repeat fetch still gives a link-only result, the call returns the existing Source and files no second one — and the match is re-asked at filing time, not trusted from the call, so a Source moved or deleted while the job fetched is not returned, and content that landed meanwhile answers `already_saved`. A lookup in the `unknown` state waits inside the call's answer window for the index to come up — the catalogue is only cold in the first seconds after a start. When the window ends with the check still unready, the call keeps the job running, and the job waits for the check within a small fixed budget before it fetches; byte dedup is no backstop, since two fetches of one page rarely give identical bytes. A check still unready at the budget's end does not stop the fetch, and the job's diagnostics say so.

Residual risks:

- A site that answers a challenge page with status 200 and without a `cf-mitigated` header looks like an article. Its text is filed, and later calls answer `already_saved`. Detecting the challenge would need a reading of page words, which the repository forbids. The person erases such a Source, and the next call fetches again.
- `sources.by_url` returns at most five Sources. When a URL has more, a Source that holds the content can fall outside the five, and the call fetches again.

### D4. Routes are rows in `link-providers`

New rows match by `hosts` or by `mime`. A host row matches by domain suffix: `substack.com` covers `*.substack.com`. Each row has:

- `route`, from a closed set that the code implements: `direct-http`, `page-capture`, `feed-list` or `link-only`;
- `max_bytes`;
- `source_kind`, the default kind for the route;
- `deployments`, with the columns `personal`, `hosted` and `business`, each `on`, `off` or `link-only`.

Selection order: a host row, then the content type of the response, then the fallback row. `link_providers.parse` accepts host and content-type rows. `keeps()` still reads extractor rows only, so `evermatter save` keeps its choice of what to download.

`personal` is a personal server. `hosted` is a consumer Cloud cell. `business` is reserved for a business tier, which does not exist yet; every Cloud cell uses `hosted` today.

The deployment setting holds the column and optional overrides. An override names a route or a host suffix and sets it to `off` or `link-only`; a host-suffix override resolves by the longest matching suffix. On a personal server, the setting is a service setting, and a malformed one fails each fetch `failed` with the setting error and what to change in the reply's diagnostics, rather than `unclassified` with the reason only in the log. On Cloud, cellctl renders it for each cell or for the fleet, as it does for `mediaEngineFleetDefault`, and refuses an unknown column or route name at render time. A vault's `_Schema/` overlay never applies to this pack. The rows govern only a fetch the service starts; a `files` handle that a Cloud cell downloads on the attachment path is not checked against them.

An undo sets an override and needs no release. On Cloud it has a cost: a change to a cellctl-rendered value restarts the pods of each cell whose rendered value changes, as a `mediaEngineFleetDefault` change does.

### D5. Defaults

| Row | `personal` | `hosted` | `business` |
|---|---|---|---|
| Web page | on | on | link-only |
| PDF document | on | on | link-only |
| Office or e-book document | on | on | link-only |
| Audio | on | on | link-only |
| RSS or Atom feed | on | on | link-only |
| Subscription publishing platform (first row: `substack.com`) | on | link-only | link-only |
| Video platforms (`youtube.com`, `youtu.be`, `instagram.com`, `facebook.com`, `fb.watch`, `x.com`, `twitter.com`, `tiktok.com`) | link-only | link-only | link-only |
| Unlicensed copy sites (`libgen.is`, `libgen.rs`, `libgen.li`, `libgen.st`, `library.lol`, `sci-hub.se`, `sci-hub.st`, `sci-hub.ru`, `z-lib.org`, `z-library.sk`, `annas-archive.org`, `annas-archive.li`, `annas-archive.se`) | link-only | link-only | link-only |

Residual risk: a platform such as Substack also serves custom domains. A host row matches the platform's own domain only, so a custom domain falls to the content-type rows.

### D6. Honest fetching

- The `User-Agent` names Evermatter and states that it fetches for one person.
- Each request fetches one item. Besides the item, it fetches only `robots.txt` and `/.well-known/tdmrep.json`: on the address's origin, and again on the final origin when a redirect crosses origins, before the body is read. The service does not crawl.
- `robots.txt` `Disallow` for the Evermatter agent token is honoured, matched as RFC 9309 defines (`*` wildcards, `$` end anchors, the most specific rule winning) through `protego`, a base dependency on both the personal and broker paths — `urllib.robotparser` on Python 3.11 and 3.12 ignores wildcards and anchors and applies the first matching rule. A `robots.txt` over the size bound is cut and parsed, as crawlers do, not a failure.
- The service never solves a bot check and never bypasses a paywall.
- A page whose schema.org JSON-LD sets `isAccessibleForFree` to false is filed as `saved_link_only` with the reason "behind a paywall". False is the JSON boolean or the string "false" in any letter case. The service reads the property from top-level JSON-LD objects, `@graph` arrays and `hasPart` entries. It parses the JSON-LD with `json`. This reads documented structured markup, not page words.
- The page's markup is parsed whole — meta and JSON-LD both — because a paywalled or reserved page must never be stored whole: a head can run to hundreds of KiB of inline CSS or JS before the marker. The parse runs in the job thread, and the row's byte cap bounds its cost; that trades parse time on very large pages for never filing a page the site kept behind a paywall or reserved.

TDMRep applies to every route: pages, documents and audio. The service applies each `tdmrep.json` rule only to the URLs that its `location` pattern matches. A reservation is `tdm-reservation: 1` in a matching `tdmrep.json` rule, in the response header or in the page's meta tag.

- In the `hosted` and `business` columns, a reserved item is saved as `saved_link_only` with the reason "this site reserves its pages". A reservation from `tdmrep.json` stops the fetch before the item. A reservation in the response or the page discards the fetched bytes, and nothing from them is filed.
- In the `personal` column, the item is saved, and the Source's provenance records the reservation and where it was found. The personal column applies only to personal installs: a cloud cell cannot take it, and the broker answers every reservation for the hosted column it serves, whatever column a cell's setting names.

### D7. What each route keeps

- **`page-capture`.** The raw HTML is the original. trafilatura extracts the main text at capture from the raw response bytes — it reads the page's own charset, so a Shift_JIS or cp1252 page does not file garbled text — and the text is filed as the supplied text through the existing `transcriptions` path. Extraction runs in the serving process, so it is bounded by a fixed HTML byte budget sized for ordinary articles: a page over it keeps the text state its engines give (`pending` where the `documents` stage can extract, `none` where it cannot) and names the reason in the diagnostics, instead of paying a near-cap page's read cost for text the 100,000-character cap would discard anyway. trafilatura ships in the `media-cpu` extra, so an install without it keeps the HTML original alone: `text` is `pending` where the `documents` stage can extract it and `none` where it cannot, and the fetch is never `unclassified`. Main text over 100,000 characters is not supplied, and the original is filed alone. Where the `documents` engine runs, the text state is `pending`, and the stored text is MarkItDown's conversion of the whole body, navigation included. Where the engine does not run, the text state is `none`. MarkItDown converts the whole body, navigation included. Changing it for every HTML file would rewrite the derived text of existing Sources, so the general extractor stays unchanged. The default kind is `webpage-snapshot`. The agent may pass `article`.
- **`direct-http`.** The file is kept. The MIME type and the magic bytes must agree with the row. A document's default kind is `article`. An audio response takes the `audio` kind, and the `speech` engine transcribes it after filing.
- **`feed-list`.** A response whose content type is an RSS or Atom feed is parsed with `defusedxml` and never filed. The call answers `refused` with up to five episodes, each with its title and enclosure URL. The agent then calls `save_source(title, enclosure_url)`, which takes the `direct-http` route through the audio row.
- **`link-only`.** The link and the note are filed as a `citation-record`, and nothing is fetched.

An agent that passes a reserved kind, such as `episode`, gets the existing reserved-kind refusal.

Every fetch follows up to three redirects; a fetch whose final response proves audio follows up to six, because podcast enclosures often pass through several measurement redirects — the final media type sets the budget. The fetcher re-validates each redirect, as today. Each hop's host takes its row's or override's verdict — a row that is `off` or `link-only` ends the fetch with that row's outcome before the body — and the gate picks the row from the response's own URL, not the request's, so a short link that redirects onto a link-only or off host is never saved in full. A redirect's fragment is dropped before the fetch, and an https-to-http hop is refused with a named reason and next step.

### D8. Failures come from protocol signals and fetcher errors

| Signal | Outcome |
|---|---|
| 401, or `WWW-Authenticate` | `refused`: a login is needed |
| 403 with `cf-mitigated: challenge` | `failed`: a bot check |
| 404 or 410 | `failed`: the item is gone |
| 429 or 503 with `Retry-After` | `failed`: throttled, with `retry_after_ms` |
| 451 | `refused`: a legal block |
| MIME or magic bytes disagree, on `direct-http` | `failed`: not the expected content |
| Over the size cap | `refused`, naming the cap |
| DNS failure | `failed`: "address not found" |
| Address that is not public | `refused` |
| Too many redirects | `failed` |
| A redirect to a plain `http://` address | `refused`: "the link redirects to a plain http address", with the next step |
| Timeout | `failed`: "try again later" |
| TLS error | `failed` |
| `robots.txt` `Disallow` | `refused`: "the site asks not to be fetched" |
| `robots.txt` unreadable (5xx or no answer) | `failed`: "the site's fetch rules could not be read; try again later" |
| Reset still failing after the retries | `failed`: "the site closed the connection" |
| A URL that carries a login | refused as `INVALID_URL`: "remove the login from the address; Evermatter fetches public pages only" |
| A caller whose job cannot be replayed | `refused`: "this sign-in cannot start a fetch that runs after the call ends" |
| anything else | `unclassified`, with diagnostics |

`SafeFetchError` gains the status and the documented headers. Today `stage_direct_artifact` turns every non-2xx status into one error.

Retries:

- The service retries only after a connection reset, or after a 429 or 503 whose `Retry-After` is at most 30 seconds.
- It retries at most 3 times.
- It never retries any other failure.
- On a personal server, the acquisition thread runs the retries.
- On Cloud, the broker runs the retries inside the single use of one grant, and all of them before the grant's window ends. The cell presents each grant once and never retries with it.

### D9. Where the fetch runs

Personal server: acquisition threads for each vault, started beside the import filer. They reuse the hardened fetcher.

Cloud:

1. During the tool call, the gateway signs an `acquire` grant. It signs under the same trigger as D1.
2. The cell's acquisition thread presents the grant to the artifact broker and starts a streamed HTTPS fetch.
3. The cell files the bytes with its own writer, as `stage_cloud_artifact` does.

The `acquire` grant has these claims:

| Claim | Value |
|---|---|
| `v` | the grant format version, as in today's grants |
| `aud` | `GRANT_AUDIENCE`, as in today's grants |
| `jti` | a fresh UUID, as in today's grants |
| `op` | `acquire` |
| `sub` | the cell, as in today's grants |
| `url_sha256` | the hex SHA-256 of the exact URL string's UTF-8 bytes, so the grant keeps a fixed size and the raw URL stays out of the forwarded header, as file grants carry descriptor digests |
| `max_bytes` | 200 MiB |
| `issued_ms` | the issue time, as in today's grants |
| `exp` | 15 minutes after `issued_ms` |

The cell sends the URL in the request body. The broker hashes it, refuses a mismatch, and drops any fragment after the match and before the fetch, because the hardened fetcher refuses fragments. The personal server's acquisition thread drops the fragment the same way. Used `acquire` grants live in their own table until `exp`, apart from file grants. Its size starts at 16,384 records: 12 slots × 900 s at about one start per slot per second, rounded up, at about 100 bytes a record. A full table ends the fetch `failed` as busy with a retry hint and fires the saturation alert. Each grant is single-use, keyed on `jti`, as today. The broker runs the narrow retries of D8 inside that one use, so the cell never presents a grant twice. The broker keeps its check that refuses a grant issued before the broker started. After a broker restart, a queued job whose grant predates the restart ends `failed` "the service restarted; call again", with a retry hint.

The broker checks `exp` only when it starts the fetch, so a job may wait for the vault's broker-call bound inside that window. The grant carries no other URL. The broker derives and fetches `robots.txt` and `/.well-known/tdmrep.json` itself, for the URL's origin and for the final origin after redirects, before it reads the body. The cell sends its resolved setting — the column and its route and host overrides — so the broker applies the same hop and final-host verdicts and narrows the cap to the row the origin's response head picks; a cap of 0 means no body is read. The cell learns the row, status, content type and length from the broker's response head before a body byte is staged. One vault's in-flight broker calls cap at two — the old lane bound — whatever their kind, so a burst of saves from one vault cannot hold the fleet's slots. The job holds no lane while the broker fetches: the small or large lane is taken only at the head, for the in-cluster copy, exactly as on the personal path, so a podcast download never blocks a page save in the same vault. A job over the bound waits in its own thread inside the grant's window, and answers busy with a retry hint when the window ends; the broker's own cap per grant `sub` (configured `slotsPerCell`, starting at 2) is only the backstop and answers busy over it. The cell never fetches the final origin's policy files itself — a cell has no public egress — and on both paths the row verdict runs before the final origin's policy read, so a kept-link host costs no policy fetch. The broker enforces the smaller of that value and the grant's `max_bytes` while it streams, and aborts the fetch over it.

A cell that receives a fetch call without a grant answers `refused`: "this service cannot fetch links yet; save the text with content and keep url". This covers a cell that is newer than its gateway.

Rollout order:

1. The Substrate gateway signs `acquire` grants.
2. The broker in this repository's chart accepts them.
3. The cells take the release.

Broker changes:

- `acquire` is an operation of its own, apart from `GRANT_OPERATIONS`, so a file grant is never valid for a link fetch. Only an `acquire` grant may carry `max_bytes` of 200 MiB, the adoption ceiling. Other operations keep their cap and their 60-second expiry.
- Small and large acquisition pools, apart from attachment fetches. Their sizes are configured. The starting sizes are 8 small slots and 4 large slots, fleet-wide. The broker stages each fetch on disk; the scratch is the chart's `scratchMiB` (default 1792 MiB), the disk the attachment fetches share, sized so both fit with headroom. These are starting values for the 10,000-cell target, where acquisitions are interactive and occasional. The saturation metric and its alert drive any resizing. A response whose head names a large or size-unknown body is fetched twice: the first pass ends at the head, the broker waits for a large slot on its event loop, and the second pass fetches the body. The double fetch is intentional: the large-slot wait holds neither an origin connection nor a broker worker.
- A saturation metric for each pool, with an alert. When no slot frees before the grant's 15-minute window ends, the job ends `failed` "the service is busy; call again", with a retry hint.
- The origin status and allow-listed headers return to the cell on success and on failure: `Retry-After`, `cf-mitigated`, `WWW-Authenticate`, `tdm-reservation`, `tdm-policy`, `Content-Type` and `Content-Length`.
- The deadline scales with size at the 256 KiB/s floor.
- The broker keeps no cross-cell cache and runs no downloader.

### D10. Filing and the job store

The job files as `evermatter save` does: a held upload, then `capture_source(files=[held], link=<record>, transcriptions=…)`, as the owner who asked. A hold is bound to a verified client session, and a caller may have none — a stdio server resolves the owner with no client binding — so the job binds its holds to the job's own identity (`link-acquire:<job id>`), which the upload store honours inside the job's scope. Custody, duplicate and expiry rules are unchanged.

The job store is new. Write intake does not fit: it queues a complete save's arguments for replay, and an acquisition must fetch before it has those arguments. Filing goes through the normal write path. When the write store is busy, that path returns a queued-write ref, and the acquisition ref then reports it — and follows it to its settled state, so `read_page` answers the write's applied or refused outcome rather than `still_working` forever.

An acquisition ref is readable only by the principal that made the call, the same rule as a queued-write ref. The store keeps a ref for 30 days. `read_page` on a ref returns its current state and does not wait: one primary-key read of its own record, and no sweep — the sweep stays on the acquirer's schedule and on `resume()`. Ownership is a lease, not a process id: the owning process rewrites each open record's lease file every few seconds, on every platform. A record whose lease is older than a few heartbeats counts as orphaned — its owner exited mid-job with no runtime to resume it — and the read that finds one closes the record as `failed` in the same step, with the save-again next step, comparing again before it writes so a record that settled in between is never overwritten; the answer is final, and a closed record is never adopted, so the caller who already saved again never sees the same ref answer `saved`. A clean stop releases the leases of the jobs it abandons, so the next start adopts them at once. `resume()` adopts only a stale-lease record and refreshes its lease under the new owner; a live lease belongs to a running process.

### D11. Limits

- Each vault has two lanes. The small lane takes pages and documents up to 25 MiB. The large lane takes audio and larger documents. Each lane runs one active job. On a personal server a lane covers the fetch; on Cloud it covers only the in-cluster copy, and the vault's in-flight broker calls cap at two whatever their kind. The broker's head pass and later body pass for a large or size-unknown body are one job's intentional double fetch, not a retry: the slot wait must not hold the origin connection or a broker worker.
- Each vault holds at most 5 open jobs, on a personal server and on Cloud. A further call answers busy with a retry hint.
- Size is checked first against `Content-Length`, then enforced while the bytes stream.

Budgets: the call waits at most 10 seconds. A page or document completes within 30 seconds at p95. An episode is bounded by its size at the 256 KiB/s floor. Each call costs one indexed duplicate lookup and one job insert. Reading a ref is one primary-key read.

## Risks

- A 200 challenge page can be filed as an article (D3).
- The five-Source lookup limit can let a second fetch through (D3).
- A platform's custom domain escapes its host row (D5).
- Sites change their terms. The host rows are data, and an override needs no release.
- On Cloud, the broker becomes a busier shared component. Its acquisition pools are separate from attachments, bounded and measured.
- The gateway change lives in another repository and ships first.

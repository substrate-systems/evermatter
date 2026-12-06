# Design

## Context

`save_source` keeps an original that the caller sends as `content` or `files`. The service never fetches `url`. The only link fetcher is `evermatter save <link>`, which runs on the person's device (change `add-link-capture`). Agents in hosted chat apps cannot run it.

The personal server has public network access and a hardened fetcher in `client_artifacts.py`. It validates the URL, resolves only global addresses, pins the connection to the resolved address and re-validates each redirect. A Cloud cell has no public egress. It fetches attachments through the artifact broker in the gateway namespace, with a gateway-signed grant that lasts 60 seconds and covers the handles of one tool call.

Load target: 10,000 tenants with one cell each.

## Goals and non-goals

Goals:

- One call takes a link to a public web page, a document or a podcast feed and returns a stored Source or a ref to its outcome.
- The same call works on a personal server and on Cloud.
- The route policy lives in a pack and the service enforces it.

Non-goals:

- Social video and audio. The service does not run a media downloader.
- Pages that render only with JavaScript.
- Searching for a link. The agent finds the link with its own web search.
- Content behind a login, a paywall or a bot check.

## Decisions

### D1. The operation is `save_source(title, url)` without content or files

A call that has `url` and has neither `content` nor `files` fetches the link. Such a call is refused today with `INVALID_SOURCE: content is empty`, so no working call changes meaning. A new tool would cost about 600 bytes of tool text and give the agent two save tools to choose between. A value that is not an `https` URL is refused with the next step: "Give the item's web address; find it with your own web search first."

### D2. One round trip when possible, one follow-up otherwise

1. The call validates the URL and selects a route (D4).
2. It runs the duplicate check (D3).
3. It enqueues one job for each canonical URL in each vault. A repeat call joins the open job.
4. It waits up to 10 seconds, inside the request budget.
5. It returns the capture result, or `exomem://acquisition/<id>` with the state `still_working`.

`read_page(ref)` is the only follow-up. It returns the final outcome. The outcome set is closed:

| Outcome | Meaning |
|---|---|
| `saved` | The original and its text are stored. |
| `saved_link_only` | The link and the note are stored, without the content. The reply gives the reason. |
| `already_saved` | A Source with the content exists. The reply gives its ref. |
| `still_working` | The job runs. The reply gives the ref. |
| `refused` | The policy or the input stops the fetch. The reply names the fix. |
| `failed` | The fetch failed. The reply names the fix. |
| `unclassified` | The fetch failed for a reason the service cannot name. The reply carries diagnostics. |

An agent can therefore never report a link-only save as the content.

### D3. The duplicate check counts only Sources that hold the content

The check uses `sources.by_url` and its `keeps_original` flag. A page Source holds content only when main text was extracted. A link-only Source does not stop a fetch. When a repeat fetch still gives a link-only result, the call returns the existing Source and files no second one. A lookup in the `unknown` state answers busy with a retry hint and fetches nothing.

Residual risk: a site that answers a challenge page with status 200 and without a `cf-mitigated` header looks like an article. Its text is filed, and later calls answer `already_saved`. Detecting the challenge would need a reading of page words, which the repository forbids. The person erases such a Source, and the next call fetches again.

### D4. Routes are rows in `link-providers`

New rows match by `hosts` or by `mime`. Each row has:

- `route`, from a closed set that the code implements: `direct-http`, `page-capture`, `rss-enclosure` or `link-only`;
- `max_bytes`;
- `deployments`, with `personal` and `hosted`, each `on`, `off` or `link-only`.

Selection order: an exact host row, then the content type of the response, then the fallback row. `link_providers.parse` accepts host and content-type rows. `keeps()` still reads extractor rows only, so `evermatter save` behaves as before.

A deployment setting selects the column. On a personal server, it is a service setting. On Cloud, cellctl renders it for each cell or for the fleet, as it does for `mediaEngineFleetDefault`. A vault's `_Schema/` overlay never applies to this pack. An undo sets a column to `off` without a release.

### D5. Defaults

| Route | Personal | Hosted |
|---|---|---|
| Web page | on | on |
| Document | on | on |
| Podcast episode from public RSS | on | on |
| Hosts whose terms forbid storing their content (first row: Substack) | on | link-only |

On hosted deployments, a page whose site reserves text and data mining is saved as `saved_link_only` with the reason "this site reserves its pages". The reservation is `tdm-reservation: 1` in `/.well-known/tdmrep.json`, in the response header or in the meta tag. When the reservation comes from `tdmrep.json`, nothing is fetched. When it comes in the page itself, the fetched bytes are discarded and not filed. On a personal server, the reservation is recorded in the Source's provenance.

### D6. Honest fetching

- The `User-Agent` names Evermatter and states that it fetches for one person.
- Each request makes one fetch. The service does not crawl.
- `robots.txt` `Disallow` for the Evermatter agent token is honoured.
- The service never solves a bot check and never bypasses a paywall.

### D7. What each route keeps

- **Web page.** The raw HTML is the original. trafilatura extracts the main text at capture, and the text is filed as the supplied text through the existing `transcriptions` path. MarkItDown converts the whole body, navigation included. Changing it for every HTML file would rewrite the derived text of existing Sources, so the general extractor stays unchanged. A page without main text is filed as `saved_link_only` with that reason. The default kind is `webpage-snapshot`. The agent may pass `article`.
- **Document.** The file is kept. The MIME type and the magic bytes must agree with the route.
- **Podcast episode.** `defusedxml` parses the feed. The enclosure is fetched and checked as audio. A feed URL without an episode choice is refused with up to five episodes and their addresses. The speech engine transcribes the file after filing.

### D8. Failures come from protocol signals

| Signal | Outcome |
|---|---|
| 401, or `WWW-Authenticate` | `refused`: a login is needed |
| 403 with `cf-mitigated: challenge` | `failed`: a bot check |
| 404 or 410 | `failed`: the item is gone |
| 429 or 503 with `Retry-After` | `failed`: throttled, with `retry_after_ms` |
| 451 | `refused`: a legal block |
| MIME or magic bytes disagree, on the document and audio routes | `failed`: not the expected content |
| anything else | `unclassified`, with diagnostics |

`SafeFetchError` gains the status and the documented headers. Today `stage_direct_artifact` turns every non-2xx status into one error.

### D9. Where the fetch runs

Personal server: one acquisition thread for each vault, started beside the import filer. It reuses the hardened fetcher.

Cloud:

1. During the tool call, the gateway signs an `acquire` grant. It lasts 60 seconds and covers the exact URL, the same-origin `robots.txt` and the same-origin `/.well-known/tdmrep.json`.
2. The cell's acquisition thread uses the grant at once. It starts a streamed HTTPS fetch through the artifact broker.
3. The cell files the bytes with its own writer, as `stage_cloud_artifact` does.

A Cloud vault holds one open acquisition. A second call answers busy with a retry hint, so no job waits past its grant. The job closes at filing. Transcription then runs in the media worker.

Broker changes:

- A separate acquisition pool, apart from attachment fetches: one acquisition for each cell and a configured global slot count. The scratch disk is sized to slots × 200 MiB, because the broker stages each fetch on disk.
- The origin status and allow-listed headers return to the cell on success and on failure: `Retry-After`, `cf-mitigated`, `WWW-Authenticate`, `tdm-reservation`, `tdm-policy`, `Content-Type` and `Content-Length`.
- `acquire` grants accept `max_bytes` up to the 200 MiB adoption ceiling. The deadline scales with size at the 256 KiB/s floor.
- The broker keeps no cross-cell cache and runs no downloader.

### D10. Filing

The job files as `evermatter save` does: a held upload, then `capture_source(files=[held], link=<record>, transcriptions=…)`, as the owner who asked.

### D11. Limits

- Each vault has one active job and one active job for each host.
- A personal server caps open jobs, then answers busy with a retry hint.
- Only GET requests retry: at most 3 times, with backoff.
- Size is checked first against `Content-Length` or the enclosure's `length`, then enforced while the bytes stream.

Budgets: the call waits at most 10 seconds. A page or document completes within 30 seconds at p95. An episode is bounded by its size at the 256 KiB/s floor. Each call costs one indexed duplicate lookup and one job insert. Reading a ref is one primary-key read.

## Risks

- A 200 challenge page can be filed as an article (D3).
- Sites change their terms. The host rows are data, and an undo needs no release.
- On Cloud, the broker becomes a busier shared component. Its acquisition pool is separate from attachments, and both pools are bounded.
- The gateway change lives in another repository and ships first.

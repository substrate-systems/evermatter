# Tasks

## 1. Contract and routes

- [x] 1.1 Let `save_source` treat `url` with blank or absent `content`, absent or empty `files` and absent or empty `options` as a fetch request (`null` counts as absent); refuse a `url` over 2048 characters with its fix; make `source_kind` optional for it; refuse `http://` with "use the https address" and a non-URL with the search hint; raise the tool text budget deliberately.
- [x] 1.2 Add the acquisition job store, the acquisition ref (caller-only, kept 30 days), the closed outcome set, the `text` state on `saved`, and `read_page` on an acquisition ref without waiting.
- [x] 1.3 Add host-suffix and content-type rows with `route`, `max_bytes`, `source_kind` and the `personal`, `hosted` and `business` columns to `link-providers`; change `link_providers.parse` to accept them; keep `keeps()` on extractor rows.
- [x] 1.4 Add the deployment setting: the column plus route and host-suffix overrides of `off` or `link-only`; a host-suffix override resolves by the longest matching suffix, a malformed setting fails each fetch with the error in the diagnostics, and cellctl validates the column and route names.
- [x] 1.5 Add the `audio` source kind.
- [x] 1.6 Add the pack-only boolean attribute `holds_work_text` to the `document-forms` registry in `document_forms.py` and to `document-forms.yaml`: true for `full-text`, false for every other form.
- [x] 1.7 Add `holds_content` to `sources.by_url`, true for an original file or a form with `holds_work_text`.
- [x] 1.8 Set the `document_form` `citation-record` on the link-only path of `link_save.py`.

## 2. Fetching

- [x] 2.1 Give `SafeFetchError` the status and documented headers, send the Evermatter `User-Agent`, and allow six redirects for a final audio response.
- [x] 2.2 Add the `page-capture` route (raw HTML original, trafilatura main text as supplied text up to 100,000 characters — the raw bytes so it reads the page's own charset, under a fixed HTML byte budget, the engine-dependent text state plus diagnostics over it — JSON-LD paywall check), the `direct-http` route (MIME and magic-byte check, document and audio) and the `feed-list` route (`defusedxml`, refusal with five episodes).
- [x] 2.3 Honour `robots.txt` (protego, RFC 9309 wildcards and anchors, oversized files cut and parsed) and TDMRep on every route, by `location` pattern and by column; map protocol signals and fetcher errors to outcomes.
- [x] 2.4 Run the small and large lanes per vault on the personal server; cap open jobs at five; apply the narrow retry rule. On the grant path, cap one vault's in-flight broker calls at two whatever their kind, hold no lane while the broker fetches, and take the small or large lane when the response head names it, for the in-cluster copy alone; the cell reads no final-origin policy files.
- [x] 2.5 Run the duplicate check on `holds_content`, join open jobs, return an existing link-only Source — re-asked at filing so a moved or deleted one is not returned — and file every link-only save as `citation-record`. `read_page` follows a queued write to its settled outcome.
- [x] 2.6 Apply each redirect hop's and the final host's row verdict before the body is read; drop a redirect's fragment and refuse an https-to-http hop with a named reason; check the capture arguments before the job starts, refusing `document_form`, `detail` and `fetch_link` with `content` or `files`.

## 3. Cloud

- [x] 3.1 Add `acquire` as a grant operation of its own, apart from `GRANT_OPERATIONS` so a file grant is never valid for a link fetch, with the claims `v`, `aud`, `jti`, `op`, `sub`, `url_sha256`, `max_bytes`, `issued_ms` and `exp`; hash the URL the cell sends and refuse a mismatch; drop a fragment after the match; keep used acquire grants in their own bounded table so they cannot crowd out file grants; keep grants single-use by `jti`; check the 15-minute expiry at fetch start; allow the 200 MiB cap for `acquire` only; end a job whose grant predates a broker restart with the restart failure.
- [x] 3.2 Make the broker derive and fetch `robots.txt` and `tdmrep.json` for the first and final origins, and enforce the smaller of the row's and the grant's `max_bytes` while streaming.
- [x] 3.3 Add the small and large broker pools with configured sizes (starting at 8 and 4 slots, scratch sized from the chart's `scratchMiB`), a saturation metric and alert, and the busy failure at window end; cap the slots one grant `sub` may hold (`slotsPerCell`, starting at 2) with a busy answer over it; read the row verdict before the final origin's policy files; pass through the status and allow-listed headers.
- [x] 3.4 Make a cell without a grant refuse the fetch with the next step.
- [x] 3.5 Render the deployment setting through cellctl, per cell and fleet-wide.
- [ ] 3.6 Roll out in order: the Substrate gateway change that signs `acquire` grants, then the broker chart, then the cells.

## 4. Guidance and proof

- [x] 4.1 Add the one-call text to the shipped ingest skill and the `save_source` description; keep the `evermatter save --browser` text.
- [x] 4.2 MCP-level tests against a local TLS server: saved page with text and link record; `already_saved`; link-only does not block; 403 with `cf-mitigated`; JSON-LD paywall as a boolean and as a string in `@graph`; an abstract that does not stop a PDF fetch; resume after restart; feed list, then an episode as audio; hosted TDM header reservation; `robots.txt` disallow. Broker tests for the grant, the pools and header pass-through.
- [ ] 4.3 Real-model check on the subscription: agents call `save_source(url)` instead of retyping, follow `still_working` with `read_page` later rather than in a loop, and relay `refused`, `saved_link_only` and the `text` state honestly; a feed URL answers with episodes and the agent saves one by its enclosure address. Evidence: a private run record, noted in the PR.
- [ ] 4.4 Live acceptance after release: a web article, a PDF and a podcast episode saved through a hosted chat app on a personal server, then on a canary cell. Evidence: a private run record, noted in the PR.
- [ ] 4.5 Before archiving, re-check the three shared link-capture requirements ("Links are fetched on the person's device", "A link that keeps only the link saves a note", "A read-only operation finds a link that is already saved") against any newer change that touches them and reconcile the wording.
- [ ] 4.6 Deferred follow-up, not built here: apply the hosted rows to `files` handle download URLs on Cloud — that path is not checked against the rows.
- [ ] 4.7 Deferred follow-up, not built here: a CI job that installs `media-cpu`, so the page-text happy-path tests run in CI.
- [x] 4.8 Apply the post-review follow-up batch: Cloud refusal of record-reservation columns, reservation-action keying, final-record compare-and-write, heartbeat adoption, markup precheck, the broker slot comment and the double-fetch note.

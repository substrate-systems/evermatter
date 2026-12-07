## MODIFIED Requirements

### Requirement: Every fetch ends in one closed outcome

The service SHALL report each fetch as one of `saved`, `saved_text_only`, `saved_link_only`, `already_saved`, `still_working`, `refused`, `failed` or `unclassified`. `saved_text_only` SHALL mean that the Source holds the work's text but not its media file. The call SHALL wait at most 10 seconds. A fetch that has not finished SHALL return `still_working` with an acquisition ref. `read_page` on that ref SHALL return the current outcome without waiting. `saved_text_only`, `saved_link_only`, `refused` and `failed` SHALL state the reason and the next step.

#### Scenario: A long fetch is followed with one read
- **WHEN** a podcast episode takes longer than 10 seconds to fetch
- **THEN** the call returns `still_working` with an acquisition ref
- **AND** `read_page` on the ref later returns `saved` with the Source ref

#### Scenario: A page without main text
- **WHEN** a fetched page yields no main text
- **THEN** the service files a link-only Source, keeps no HTML and reports `saved_link_only` with that reason

#### Scenario: A captioned video on a cell without the speech engine
- **WHEN** a Cloud cell without the `speech` engine saves a captioned YouTube video through the `captions-vendor` route
- **THEN** the service reports `saved_text_only`, says that the video file was not kept, and gives the next step "upload the file to keep it" without promising a transcription

### Requirement: The provider pack selects the route

The `link-providers` pack SHALL hold rows matched by host suffix or by content type. Each row SHALL carry a `route` from the closed set `direct-http`, `page-capture`, `feed-list`, `captions-vendor` and `link-only`, a `max_bytes` and a default `source_kind`. Each row SHALL carry a state of `on`, `off` or `link-only` for each of the `personal`, `hosted` and `business` columns. A host row SHALL match its domain and every subdomain. A host row MAY carry `canonical_url`, `id_from` and `id_shape`.

#### Scenario: A host whose terms forbid storing content
- **WHEN** a hosted cell receives a link to `writer.substack.com` and the `substack.com` row is `link-only` for `hosted`
- **THEN** the service saves the link and the note and reports `saved_link_only` with the row's reason

### Requirement: The service fetches honestly

Each fetch SHALL send a `User-Agent` that names Evermatter and states that it fetches for one person. Each request SHALL fetch one item and, besides it, only its origin's `robots.txt` and `/.well-known/tdmrep.json`. The service SHALL NOT crawl. It SHALL honour a `robots.txt` `Disallow` for its agent token. It SHALL NOT use a person's login or cookies, solve a bot check or bypass a paywall. The `captions-vendor` route requests nothing from the origin; this requirement SHALL NOT apply to it, and the requirements on that route SHALL govern it instead.

#### Scenario: robots.txt disallows the agent
- **WHEN** a site's `robots.txt` disallows the Evermatter agent token for the path
- **THEN** the service does not fetch the item and reports `refused` with "the site asks not to be fetched"

### Requirement: A text and data mining reservation keeps a hosted fetch to the link

In the `hosted` and `business` columns, an item whose site reserves text and data mining with TDMRep SHALL be saved as a link only, on every route except `captions-vendor`, which requests nothing from the origin. The service SHALL apply a `tdmrep.json` rule only to URLs that its `location` pattern matches. A reservation in the response header or the page SHALL discard the fetched bytes. In the `personal` column, the Source's provenance SHALL record the reservation.

#### Scenario: A hosted fetch meets a TDM reservation in the header
- **WHEN** a hosted fetch receives a page with `tdm-reservation: 1` in its response header
- **THEN** the service discards the bytes, files nothing from them and reports `saved_link_only` with the reason "this site reserves its pages"

#### Scenario: A reservation covers an audio file
- **WHEN** a hosted fetch is for an audio URL that a `tdmrep.json` rule with `tdm-reservation: 1` matches
- **THEN** the service fetches no audio and reports `saved_link_only`

#### Scenario: A rule for another path
- **WHEN** a site's only `tdmrep.json` rule has a `location` pattern that does not match the URL
- **THEN** the service fetches and files the item

#### Scenario: A personal server meets a reservation
- **WHEN** a personal server fetches a page with `tdm-reservation: 1` in its response header
- **THEN** the service files the page and records the reservation and its location in the Source's provenance

### Requirement: Retries are narrow

The service SHALL retry a fetch only after a connection reset, or after a 429 or 503 whose `Retry-After` is at most 30 seconds. It SHALL retry at most three times. It SHALL NOT retry any other failure. On a personal server, the acquisition thread SHALL run the retries. On Cloud, the broker SHALL run them, as the single-use grant requires. Vendor calls on the `captions-vendor` route SHALL follow that route's retry rule instead.

#### Scenario: A short throttle
- **WHEN** a site answers 503 with `Retry-After: 5`
- **THEN** the service waits 5 seconds and fetches again

### Requirement: The broker fetches the site policy itself

The broker SHALL derive and fetch `robots.txt` and `/.well-known/tdmrep.json` for the URL's origin and for the final origin after redirects, on every route except `captions-vendor`. An `acquire` grant SHALL carry no other URL.

#### Scenario: A redirect to another origin
- **WHEN** a granted URL redirects to another origin
- **THEN** the broker fetches that origin's `robots.txt` and `tdmrep.json` before it fetches the item

#### Scenario: A captions request
- **WHEN** the broker serves a `captions-vendor` request
- **THEN** it fetches nothing from youtube.com

### Requirement: The broker returns the origin's signals and keeps no copy

On every route except `captions-vendor`, the broker SHALL return the origin status and the allow-listed headers `Retry-After`, `cf-mitigated`, `WWW-Authenticate`, `tdm-reservation`, `tdm-policy`, `Content-Type` and `Content-Length`, on success and on failure. On `captions-vendor`, it SHALL return the vendor-neutral document or the mapped vendor answer. It SHALL keep no copy after the cell pulls the result and SHALL share no copy between cells.

#### Scenario: An origin throttles through the broker
- **WHEN** an origin answers a broker fetch with 429 and `Retry-After`
- **THEN** the cell receives the status and the header and reports `failed` with `retry_after_ms`

## ADDED Requirements

### Requirement: A host row may map every link form to one canonical address

When a host row carries `canonical_url`, `id_from` and `id_shape`, the service SHALL parse the URL with a URL parser and take the item's id from the first `id_from` entry that matches. Each entry SHALL read the id from a named query parameter or from a path segment by index. The service SHALL check the id against `id_shape`. When no entry yields an id that fits the shape, the service SHALL save the link only, with the row's reason.

#### Scenario: A channel link
- **WHEN** a person saves a YouTube channel address that carries no video id
- **THEN** the service saves the link only, with the row's reason, and causes no vendor request

### Requirement: Each step uses the address it needs

The duplicate lookup SHALL check the canonical address and the URL as given, and the join on an open job SHALL key on the canonical address. The link record SHALL carry the canonical address. The cell SHALL present the URL as given to the broker, because the grant binds that string, and the broker SHALL derive the canonical address itself.

#### Scenario: Two share links to one video
- **WHEN** a person saves `https://youtu.be/AbCdEfGhIjK?si=x` and then `https://m.youtube.com/watch?v=AbCdEfGhIjK&t=30`
- **THEN** both map to `https://www.youtube.com/watch?v=AbCdEfGhIjK`
- **AND** the second save answers `already_saved` and causes no vendor request

### Requirement: The broker serves the captions route only to enabled cells

The artifact broker SHALL serve `captions-vendor` only for a cell on its enabled list. The list SHALL be a mounted file that the broker re-reads when it changes, without a restart, and SHALL ship empty. The broker SHALL check that the URL's host row has the route `captions-vendor`. For any other cell, the broker SHALL make no vendor request, and the cell SHALL save the link only with the row's reason.

#### Scenario: A cell that is not listed
- **WHEN** a hosted cell not on the broker's list saves a YouTube video
- **THEN** the vendor receives no request, and the save answers `saved_link_only` with the row's reason

#### Scenario: A cell added to the list
- **WHEN** the operator adds a cell to the enabled list
- **THEN** the broker serves that cell within a few minutes, and no broker pod restarts

### Requirement: The broker asks the vendor for existing captions only

The broker SHALL ask the vendor only for a video's existing captions, and SHALL never ask it to transcribe audio. It SHALL return one vendor-neutral document with the timed segments, the language, the available languages and a `retrieved_via` label.

#### Scenario: A video without captions
- **WHEN** the vendor answers that a video has no captions
- **THEN** the broker asks for no transcription, and the save answers `saved_link_only` with the next step for the cell's engines

### Requirement: Vendor calls are bounded by the grant's window

The broker SHALL retry a vendor server error or rate limit at most twice, with backoff, inside the grant's window. When the vendor answers with a job, the broker SHALL poll it inside the same window.

#### Scenario: A job that outlives the window
- **WHEN** the vendor's job for a long video is still running when the grant's window ends
- **THEN** the save answers `failed` with "the transcript took too long; call again"

### Requirement: The vendor key stays in the broker

The vendor key SHALL appear in no reply, log line, metric label or diagnostic.

#### Scenario: The key in a failure
- **WHEN** a vendor call fails with an error that quotes the request
- **THEN** neither the reply nor the broker's log contains the key

### Requirement: Vendor answers map to outcomes with a next step

The service SHALL map a private or removed video, and a restricted video, to `saved_link_only` with a next step to upload the file. It SHALL map a rate limit or server error that persists after retries to `failed` with a retry hint. The next step SHALL promise a transcription only where the cell runs the `speech` engine.

#### Scenario: A private video
- **WHEN** the vendor answers that the video is private or removed
- **THEN** the save answers `saved_link_only` with "This video is private or removed; upload the file instead."

### Requirement: A daily cap bounds vendor spend

The broker SHALL count vendor requests per UTC day for the fleet, each at a configured worst-case credit cost, and SHALL stop at a configured cap. Over the cap, the save SHALL answer `failed` with "YouTube transcripts reached today's limit" and `retry_after_ms` to the next 00:00 UTC, and SHALL file nothing.

#### Scenario: The cap is reached, then the next day
- **WHEN** the day's count reaches the cap, a cell saves a captioned video, and the person saves it again after 00:00 UTC
- **THEN** the first save makes no vendor request and files nothing
- **AND** the second save files one Source

### Requirement: A spent vendor quota pauses the route

When the vendor answers that the account's quota is spent, the save SHALL answer `failed` with "YouTube transcripts are paused until the monthly allowance renews" and SHALL file nothing, and the broker SHALL raise an alert to the operator.

#### Scenario: The quota runs out
- **WHEN** the vendor answers a request with its quota-spent status
- **THEN** the save answers `failed` with the pause text, nothing is filed, and the operator receives an alert

### Requirement: A captions save files the transcript with its provenance

The cell SHALL file one Source with the `document_form` `full-text`. Its original SHALL be a plain-text document that begins with a provenance header and continues with timed lines. The service SHALL write the header from the canonical address, the captions' origin, the broker's `retrieved_via`, the retrieval date, the language and the duration; no caller field SHALL reach it.

#### Scenario: A transcript longer than 100,000 characters
- **WHEN** a three-hour lecture's captions exceed 100,000 characters
- **THEN** the original holds the whole transcript, and a search for a phrase from its end finds the Source

#### Scenario: The person uploads the video later
- **WHEN** a person later uploads the file of a video saved by its captions
- **THEN** the upload files through the file path, and the captions document is not used as that upload's transcription

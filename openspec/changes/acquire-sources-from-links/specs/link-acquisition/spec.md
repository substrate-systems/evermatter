## ADDED Requirements

### Requirement: A link alone asks the service to fetch it

`save_source` SHALL treat a call that has `url` and has neither `content` nor `files` as a request to fetch that link. The service SHALL refuse a value that is not an `https` URL, and the refusal SHALL tell the caller to find the item's web address with its own search. Every call that `save_source` accepted before this change SHALL keep its meaning.

#### Scenario: An agent saves an article by its link
- **WHEN** an agent calls `save_source(title, url)` for a public article
- **THEN** the service fetches the page and stores its HTML as the original and its main text as the supplied text
- **AND** the reply has the outcome `saved` and the Source ref

#### Scenario: The value is not a web address
- **WHEN** an agent calls `save_source(title, url)` with a title in place of the address
- **THEN** the service refuses and tells the agent to find the item's web address with its own search

### Requirement: Every fetch ends in one closed outcome

The service SHALL report each fetch as one of `saved`, `saved_link_only`, `already_saved`, `still_working`, `refused`, `failed` or `unclassified`. The call SHALL wait at most 10 seconds. A fetch that has not finished SHALL return `still_working` with an acquisition ref. `read_page` on that ref SHALL return the final outcome. `saved_link_only`, `refused` and `failed` SHALL state the reason and the next step.

#### Scenario: A long fetch is followed with one read
- **WHEN** a podcast episode takes longer than 10 seconds to fetch
- **THEN** the call returns `still_working` with an acquisition ref
- **AND** `read_page` on the ref later returns `saved` with the Source ref

#### Scenario: A page without main text
- **WHEN** a fetched page yields no main text
- **THEN** the service stores the link and the note and reports `saved_link_only` with that reason

### Requirement: A Source that holds the content stops a second fetch

The service SHALL check the canonical URL before it fetches. A Source that holds the content SHALL answer `already_saved` with its ref. A link-only Source SHALL NOT stop a fetch. A repeat that still gives a link-only result SHALL return the existing Source and SHALL NOT file a second one. A check that cannot complete SHALL answer busy with a retry hint and SHALL NOT fetch.

#### Scenario: A link saved before without content
- **WHEN** a URL has only a link-only Source and the caller saves it again
- **THEN** the service fetches the link

#### Scenario: Two calls for the same link
- **WHEN** a second call for a URL arrives while the first fetch runs
- **THEN** the second call joins the open job and no second fetch starts

### Requirement: The provider pack selects the route and the service enforces it

The `link-providers` pack SHALL hold rows matched by host or content type, each with a `route` from the closed set `direct-http`, `page-capture`, `rss-enclosure` and `link-only`, a `max_bytes` and a state for the `personal` and `hosted` deployments. The service SHALL select an exact host row first, then a content-type row, then the fallback row. A deployment setting SHALL select the column. A vault overlay SHALL NOT change the pack.

#### Scenario: A host whose terms forbid storing content
- **WHEN** a hosted cell receives a link to a host whose row is `link-only` for hosted
- **THEN** the service saves the link and the note and reports `saved_link_only` with the row's reason

#### Scenario: The operator turns a route off
- **WHEN** the deployment setting sets the page route to `off`
- **THEN** a page link is refused with the reason, and no release was needed

### Requirement: The service fetches honestly

Each fetch SHALL send a `User-Agent` that names Evermatter and states that it fetches for one person. The service SHALL make one fetch for each request and SHALL NOT crawl. It SHALL honour a `robots.txt` `Disallow` for its agent token. It SHALL NOT use a person's login or cookies, solve a bot check or bypass a paywall.

#### Scenario: robots.txt disallows the agent
- **WHEN** a site's `robots.txt` disallows the Evermatter agent token for the path
- **THEN** the service does not fetch the page and reports the reason

### Requirement: A text and data mining reservation keeps a hosted fetch to the link

On a hosted deployment, a page whose site reserves text and data mining with TDMRep SHALL be saved as a link only, and its fetched bytes SHALL NOT be filed. On a personal server, the reservation SHALL be recorded in the Source's provenance.

#### Scenario: A hosted fetch meets a TDM reservation in the header
- **WHEN** a hosted fetch receives a page with `tdm-reservation: 1` in its response header
- **THEN** the service discards the bytes, files nothing from them and reports `saved_link_only` with the reason "this site reserves its pages"

### Requirement: Failures come from protocol signals

The service SHALL map a failed fetch to an outcome from the HTTP status, the documented headers `WWW-Authenticate`, `cf-mitigated` and `Retry-After`, and, on the document and audio routes, the agreement of MIME type and magic bytes. It SHALL NOT read page text or error text to decide the outcome. A failure without a known signal SHALL be `unclassified` with diagnostics.

#### Scenario: A bot check
- **WHEN** a site answers 403 with `cf-mitigated: challenge`
- **THEN** the service reports `failed` with the bot-check reason and its next step, and writes nothing

#### Scenario: Throttling
- **WHEN** a site answers 429 with `Retry-After`
- **THEN** the service reports `failed` with `retry_after_ms`

### Requirement: Each route keeps a defined original

A page route SHALL keep the raw HTML as the original and file its extracted main text as the supplied text. A document route SHALL keep the file when its MIME type and magic bytes agree. An RSS route SHALL parse the feed, fetch the chosen enclosure, check it as audio and file it with the audio source kind. A feed URL without a chosen episode SHALL be refused with at most five episodes and their addresses.

#### Scenario: A feed without an episode
- **WHEN** an agent saves a podcast feed URL
- **THEN** the service refuses and lists at most five episodes with their addresses

#### Scenario: A PDF address that serves HTML
- **WHEN** a document link answers 200 with an HTML page
- **THEN** the service reports `failed` because the content is not the expected document

### Requirement: Fetches are bounded

Each vault SHALL run at most one fetch at a time and at most one for each host. A Cloud vault SHALL hold at most one open acquisition, and a further call SHALL answer busy with a retry hint. Only GET requests SHALL retry, at most three times, with backoff. The service SHALL check the size before the transfer where the size is known and SHALL enforce it while the bytes stream.

#### Scenario: A second link on a Cloud vault
- **WHEN** a Cloud vault has an open acquisition and the agent saves another link
- **THEN** the call answers busy with a retry hint

### Requirement: The gateway signs an acquire grant for each Cloud fetch

On Cloud, the gateway SHALL sign an `acquire` grant during the tool call. The grant SHALL last 60 seconds and SHALL cover the exact URL, the same-origin `robots.txt` and the same-origin `/.well-known/tdmrep.json`. The broker SHALL refuse a fetch of any other address with that grant.

#### Scenario: A grant for another address
- **WHEN** the cell presents an `acquire` grant for a URL other than the one it fetches
- **THEN** the broker refuses the fetch

### Requirement: The broker runs acquisitions apart from attachment fetches

The broker SHALL run acquisitions in a pool separate from attachment fetches, with one acquisition for each cell and a configured global limit. It SHALL return the origin status and the allow-listed headers `Retry-After`, `cf-mitigated`, `WWW-Authenticate`, `tdm-reservation`, `tdm-policy`, `Content-Type` and `Content-Length`. It SHALL keep no copy after the cell pulls the bytes and SHALL share no copy between cells.

#### Scenario: An attachment save while a podcast downloads
- **WHEN** one cell's acquisition streams a large episode through the broker
- **THEN** attachment fetches from that cell and other cells still get a slot

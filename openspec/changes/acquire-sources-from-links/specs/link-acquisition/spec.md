## ADDED Requirements

### Requirement: A link alone asks the service to fetch it

`save_source` SHALL fetch the link when the call has `url`, `content` is absent or blank, `files` is absent or empty, and `options` is absent or empty; `null` counts as absent. The call MAY carry the top-level `title`, `source_kind`, `domain`, `projects`, `tags`, `why` and `sensitivity`. `source_kind` SHALL be optional, and the route's default kind SHALL apply. A call with `url`, no `content` and non-empty `options` SHALL keep today's behaviour.

#### Scenario: An agent saves an article by its link
- **WHEN** an agent calls `save_source(title, url)` for a public article
- **THEN** the service fetches the page and stores its HTML as the original and its main text as the supplied text
- **AND** the reply has the outcome `saved`, the Source ref and `text: ready`

#### Scenario: A link with options keeps today's behaviour
- **WHEN** an agent calls `save_source` with `url`, no `content` and non-empty `options`
- **THEN** the service answers as it did before this change and fetches nothing

#### Scenario: An address longer than 2048 characters
- **WHEN** an agent calls `save_source(title, url)` with a `url` of 2049 characters
- **THEN** the service refuses with "shorten the address (remove tracking parameters) or save the text with content" and fetches nothing

#### Scenario: An empty files list
- **WHEN** an agent calls `save_source(title, url, files=[])`
- **THEN** the service treats the call as a fetch request

### Requirement: A fetch call's arguments are checked before the job starts

A fetch call SHALL check its capture arguments with a `content` save's checks before the job starts: `title`, `sensitivity` and `domain` take the same refusals, and `document_form` and `detail` are refused with the instruction to drop them. `fetch_link` together with `content` or `files` SHALL be refused.

#### Scenario: A form on a url-only fetch
- **WHEN** an agent calls `save_source(title, url, document_form="full-text")`
- **THEN** the service refuses, tells the agent to drop `document_form`, and fetches nothing

#### Scenario: fetch_link with content
- **WHEN** a caller sends `fetch_link` together with `content` or `files`
- **THEN** the service refuses the combination and fetches nothing

### Requirement: The service refuses an address it cannot fetch

The service SHALL refuse an `http://` URL with "use the https address". It SHALL refuse a value that is not a URL and tell the caller to find the item's web address with its own search. It SHALL refuse a URL that carries a login with "remove the login from the address; Evermatter fetches public pages only".

#### Scenario: The value is not a web address
- **WHEN** an agent calls `save_source(title, url)` with a title in place of the address
- **THEN** the service refuses and tells the agent to find the item's web address with its own search

#### Scenario: The address uses http
- **WHEN** an agent calls `save_source(title, url)` with an `http://` URL
- **THEN** the service refuses with "use the https address" and fetches nothing

#### Scenario: The address carries a login
- **WHEN** an agent calls `save_source(title, url)` with `https://user:pass@site.example/a`
- **THEN** the service refuses with "remove the login from the address; Evermatter fetches public pages only" and fetches nothing

### Requirement: The file handle path stays outside this policy

The route policy of this capability SHALL NOT apply to the `files` handle path, which fetches file handles that the caller supplies.

#### Scenario: A call with file handles
- **WHEN** an agent calls `save_source` with `url` and `files`
- **THEN** the service stores the files as before and selects no route

### Requirement: Every fetch ends in one closed outcome

The service SHALL report each fetch as one of `saved`, `saved_link_only`, `already_saved`, `still_working`, `refused`, `failed` or `unclassified`. The call SHALL wait at most 10 seconds. A fetch that has not finished SHALL return `still_working` with an acquisition ref. `read_page` on that ref SHALL return the current outcome without waiting. `saved_link_only`, `refused` and `failed` SHALL state the reason and the next step.

#### Scenario: A long fetch is followed with one read
- **WHEN** a podcast episode takes longer than 10 seconds to fetch
- **THEN** the call returns `still_working` with an acquisition ref
- **AND** `read_page` on the ref later returns `saved` with the Source ref

#### Scenario: A page without main text
- **WHEN** a fetched page yields no main text
- **THEN** the service files a link-only Source, keeps no HTML and reports `saved_link_only` with that reason

### Requirement: An unconfirmed save is never called not saved

When the service cannot tell whether an item was stored, it SHALL answer `unclassified`, say that the save is not confirmed, and tell the caller to save the link again. It SHALL NOT then say that the item was not saved.

#### Scenario: A save whose outcome stays unknown
- **WHEN** no answer of the write path, direct or queued, says whether the item was stored
- **THEN** the reply is `unclassified`, and `user_summary` says that the save is not confirmed
- **AND** saving the link again finds a stored copy

#### Scenario: A restart after the save was sent
- **WHEN** the service stops before the write path answers, and the next start adopts the job
- **THEN** the job looks for the stored copy before it fetches again
- **AND** a failure in that run answers that the save is not confirmed

### Requirement: A saved reply states whether the text exists

`saved` SHALL mean that the original is stored. Every `saved` reply SHALL report `text`. `ready` SHALL mean the Source's text is stored. `pending` SHALL mean an engine will extract it later. `none` SHALL mean no engine will extract it.

#### Scenario: A Cloud cell without the speech engine saves an episode
- **WHEN** a Cloud cell without the `speech` engine saves an audio file by its link
- **THEN** the reply reports `saved` with `text: none`

#### Scenario: A personal server saves an episode
- **WHEN** a personal server with the `speech` engine saves an audio file by its link
- **THEN** the reply reports `saved` with `text: pending`

### Requirement: A page marked as paid is saved as a link

A page SHALL be filed as `saved_link_only` with the reason "behind a paywall" when its schema.org JSON-LD marks it as not free. That mark is `isAccessibleForFree` set to the JSON boolean `false` or to the string "false" in any letter case. The service SHALL read the property from top-level JSON-LD objects, from `@graph` arrays and from `hasPart` entries. It SHALL parse the JSON-LD as JSON and SHALL NOT read page words to decide.

#### Scenario: A soft paywall as a boolean
- **WHEN** a fetched page carries a top-level JSON-LD object with `"isAccessibleForFree": false`
- **THEN** the service files nothing from the page and reports `saved_link_only` with the reason "behind a paywall"

#### Scenario: A soft paywall as a string inside a graph
- **WHEN** a fetched page carries JSON-LD whose `@graph` array holds an object with `"isAccessibleForFree": "False"`
- **THEN** the service files nothing from the page and reports `saved_link_only` with the reason "behind a paywall"

### Requirement: An acquisition ref belongs to its caller

An acquisition ref SHALL be readable only by the principal that made the call, the same rule as a queued-write ref. A call whose sign-in cannot carry such a job SHALL be refused with "this sign-in cannot start a fetch that runs after the call ends". The service SHALL keep each ref for 30 days. Filing SHALL go through the normal write path. When the write store is busy, the acquisition ref SHALL report the queued-write ref and SHALL follow it to its settled outcome.

#### Scenario: Another principal reads the ref
- **WHEN** a principal other than the caller calls `read_page` on an acquisition ref
- **THEN** the service answers as for a ref that does not exist

#### Scenario: An expired record
- **WHEN** an acquisition ref's record has expired
- **THEN** `read_page` answers as for a ref that does not exist; the read runs no sweep, which stays on the acquirer's schedule

#### Scenario: The owning process is gone
- **WHEN** an open job's lease is older than a few heartbeats, because its owning process stopped rewriting it
- **THEN** `read_page` answers `failed` and tells the caller to save the link again
- **AND** when that process had already sent the save, `read_page` answers that the save is not confirmed

#### Scenario: A live lease
- **WHEN** an open job's lease is fresh
- **THEN** the job belongs to a running process: `read_page` answers `still_working`, and no restart adopts it

#### Scenario: A caller whose job cannot be replayed
- **WHEN** a caller whose sign-in has no replayable scope calls `save_source(title, url)`
- **THEN** the service refuses with "this sign-in cannot start a fetch that runs after the call ends"

#### Scenario: The write store is busy at filing
- **WHEN** the job's write is queued because the write store is busy
- **THEN** `read_page` on the acquisition ref reports the queued-write ref

#### Scenario: A queued write that settles
- **WHEN** a job closed behind a queued write and that write has since been applied
- **THEN** `read_page` on the acquisition ref reports the write's settled outcome, not `still_working`

### Requirement: A Source that holds the content stops a second fetch

The service SHALL check the canonical URL with `sources.by_url` before it fetches. A Source that holds the content SHALL answer `already_saved`; any other SHALL NOT stop a fetch. A repeat that still gives a link-only result SHALL return the existing Source, re-asked at filing so a moved or deleted one is not returned, and SHALL NOT file a second one. An `unknown` check SHALL wait inside the call's window, then a fixed budget in the job; still unready SHALL NOT stop the fetch.

#### Scenario: A link saved before without content
- **WHEN** a URL has only a link-only Source and the caller saves it again
- **THEN** the service fetches the link

#### Scenario: The earlier-save check is unready at the call's window end
- **WHEN** the `sources.by_url` lookup still answers `unknown` when the call's answer window ends
- **THEN** the call answers `still_working` with the acquisition ref, and the job waits for the check once more before it fetches

#### Scenario: The check stays unready past the job's budget
- **WHEN** the `sources.by_url` lookup still answers `unknown` when the job's wait budget ends
- **THEN** the job fetches, and its diagnostics name the check it could not finish

#### Scenario: Two calls for the same link
- **WHEN** a second call for a URL arrives while the first fetch runs
- **THEN** the second call joins the open job and no second fetch starts

### Requirement: The URL lookup reports whether a Source holds the content

`sources.by_url` SHALL report `holds_content` for each Source. `holds_content` SHALL be true when the Source keeps an original file, or when its `document_form` has `holds_work_text` set to true. A Source with no form SHALL NOT hold the content.

#### Scenario: A text Source that holds the content
- **WHEN** a URL has a text Source whose `document_form` is `full-text`
- **THEN** `sources.by_url` reports `holds_content: true` for it, and a fetch call answers `already_saved`

#### Scenario: An abstract does not stop a PDF fetch
- **WHEN** a URL has only a text Source whose `document_form` is `abstract`, and an agent saves the PDF at that URL
- **THEN** `sources.by_url` reports `holds_content: false`, and the service fetches the PDF

#### Scenario: A text Source without a form does not stop a fetch
- **WHEN** a URL has only a text Source saved with `content` and `url` and no `document_form`
- **THEN** `sources.by_url` reports `holds_content: false`, and the service fetches the link

### Requirement: A document form declares whether it holds the work's text

The `document-forms` pack SHALL declare the closed boolean attribute `holds_work_text`. It SHALL be true for `full-text` and false for every other shipped form. The attribute SHALL be pack-only, so a form that a vault adds SHALL hold no work text. Code SHALL read the attribute and SHALL NOT branch on a form key.

#### Scenario: A form that a vault adds
- **WHEN** a URL has only a text Source whose `document_form` a vault added
- **THEN** `sources.by_url` reports `holds_content: false`, and the service fetches the link

### Requirement: A link-only save files a citation record

Every link-only save that this capability files SHALL carry the `document_form` `citation-record`.

#### Scenario: A host row that is link-only
- **WHEN** the service files a link-only Source for a link
- **THEN** the Source has the `document_form` `citation-record`

### Requirement: The provider pack selects the route

The `link-providers` pack SHALL hold rows matched by host suffix or by content type. Each row SHALL carry a `route` from the closed set `direct-http`, `page-capture`, `feed-list` and `link-only`, a `max_bytes` and a default `source_kind`. Each row SHALL carry a state of `on`, `off` or `link-only` for each of the `personal`, `hosted` and `business` columns. A host row SHALL match its domain and every subdomain.

#### Scenario: A host kept to the link on a hosted cell
- **WHEN** a hosted cell receives a link to `writer.substack.com` and the `substack.com` row is `link-only` for `hosted`
- **THEN** the service saves the link and the note and reports `saved_link_only` with the row's reason

### Requirement: The host rows govern only fetches the service starts

A host row's or override's verdict SHALL apply only to a fetch this service starts. A download the service serves another way, such as a `files` handle on Cloud, SHALL NOT be checked against the rows.

#### Scenario: A files handle ignores the host rows
- **WHEN** a Cloud cell downloads a `files` handle on an `off` or `link-only` host
- **THEN** the host row's verdict does not apply

### Requirement: The service selects rows in a fixed order

The service SHALL select a host row first, then a content-type row, then the fallback row. A vault overlay SHALL NOT change the pack. The defaults SHALL set pages, documents, audio and feeds `on` for `personal` and `hosted`, and `link-only` for `business`.

#### Scenario: The business column
- **WHEN** a deployment that selects the `business` column receives a link to a public article
- **THEN** the service saves the link and the note and reports `saved_link_only`

### Requirement: A deployment setting selects the column and its overrides

A deployment setting SHALL select the column. It MAY override a route or a host suffix with `off` or `link-only`; a host-suffix override SHALL resolve by the longest matching suffix. On a personal server, the setting SHALL be a service setting; on Cloud, cellctl SHALL render it for each cell or for the fleet and SHALL refuse an unknown column or route name. A malformed setting SHALL fail each fetch with what to change in the diagnostics. An override SHALL take effect without a release.

#### Scenario: The operator turns a route off
- **WHEN** the operator sets an override of `page-capture` to `off` in the deployment setting
- **THEN** a page link is refused with the reason, and no new release was installed

#### Scenario: A malformed setting
- **WHEN** the link-acquisition setting cannot be parsed
- **THEN** each fetch reports `failed`, and the diagnostics carry the setting error and what to change

#### Scenario: The longest suffix wins
- **WHEN** the setting overrides `example.com` to `link-only` and `longer.example.com` to `off`
- **THEN** a link to `longer.example.com` takes the `off` verdict

### Requirement: The service fetches honestly

Each fetch SHALL send a `User-Agent` that names Evermatter and states that it fetches for one person. Each request SHALL fetch one item and, besides it, only the `robots.txt` and `/.well-known/tdmrep.json` of the URL's origin and, after a redirect to another origin, of the final origin, read before the response body. The service SHALL NOT crawl. It SHALL honour a `robots.txt` `Disallow` for its agent token. It SHALL NOT use a person's login or cookies, solve a bot check or bypass a paywall.

#### Scenario: robots.txt disallows the agent
- **WHEN** a site's `robots.txt` disallows the Evermatter agent token for the path
- **THEN** the service does not fetch the item and reports `refused` with "the site asks not to be fetched"

### Requirement: robots.txt is honoured by RFC 9309

The service SHALL match `robots.txt` rules as RFC 9309 defines them: `*` wildcards, `$` end anchors and the most specific rule winning. A `robots.txt` over the size bound SHALL be cut at the bound and parsed, not failed.

#### Scenario: A wildcard and an anchor
- **WHEN** `robots.txt` carries `Disallow: /*.pdf$`
- **THEN** the service refuses `/files/paper.pdf` and may still fetch a page elsewhere

#### Scenario: A more specific Disallow
- **WHEN** `robots.txt` carries `Allow: /` before `Disallow: /private/`
- **THEN** the service refuses `/private/post`

#### Scenario: An oversized robots.txt
- **WHEN** a `robots.txt` exceeds the size bound
- **THEN** the service cuts it to the bound, parses it and applies its rules

### Requirement: A redirect hop's host takes its row's verdict

Each redirect hop's host and the final host SHALL take its row's or override's verdict before the response body is read: an `off` or `link-only` verdict ends the fetch with the row's outcome and reason. A redirect's fragment SHALL be dropped; an https-to-http hop SHALL be refused with a named reason and next step.

#### Scenario: A short link onto a link-only host
- **WHEN** a link redirects onto a host whose row or override is `link-only`
- **THEN** the service files nothing from the page and reports `saved_link_only` with the row's reason

#### Scenario: An https-to-http hop
- **WHEN** a link's redirect targets a plain `http://` address
- **THEN** the service refuses with the named reason and next step

### Requirement: A text and data mining reservation follows the column

The pack SHALL name each column's answer to a reservation: `record` saves the item and notes it in the Source's provenance; `link-only` saves only the link. Cell and broker SHALL read that one value and SHALL NOT branch on a column key. The service SHALL apply a `tdmrep.json` rule only to URLs that its `location` pattern matches. A reservation under `link-only` in the response header or the page SHALL discard the fetched bytes.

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

### Requirement: Failures come from protocol signals

The service SHALL map a failed fetch to an outcome from the HTTP status and the documented headers `WWW-Authenticate`, `cf-mitigated` and `Retry-After`. On the `direct-http` route, it SHALL also use the agreement of MIME type and magic bytes. It SHALL NOT read page text or error text to decide the outcome. A failure without a known signal SHALL be `unclassified` with diagnostics.

#### Scenario: A bot check
- **WHEN** a site answers 403 with `cf-mitigated: challenge`
- **THEN** the service reports `failed` with the bot-check reason and its next step, and writes nothing

#### Scenario: The site refuses automated access
- **WHEN** a site answers 403 without `cf-mitigated`
- **THEN** the service reports `failed` with the refusal reason and its next step, and writes nothing

#### Scenario: The site has an error
- **WHEN** a site answers 503 without `Retry-After`
- **THEN** the service reports `failed` with the site-error reason and its next step, and does not retry

#### Scenario: Throttling
- **WHEN** a site answers 429 with `Retry-After: 120`
- **THEN** the service reports `failed` with `retry_after_ms` and does not retry

### Requirement: The fetcher's errors map to outcomes

The service SHALL map the fetcher's errors as follows. Over the size cap SHALL be `refused`, naming the cap. A DNS failure SHALL be `failed` "address not found". An address that is not public SHALL be `refused`. Too many redirects SHALL be `failed`. A timeout SHALL be `failed` "try again later". A TLS error SHALL be `failed`. A connection reset still failing after the retries SHALL be `failed` "the site closed the connection".

#### Scenario: A file over the cap
- **WHEN** a document's `Content-Length` exceeds its row's `max_bytes`
- **THEN** the service reports `refused` and names the cap

#### Scenario: An unknown host
- **WHEN** the URL's host does not resolve
- **THEN** the service reports `failed` with "address not found"

#### Scenario: The site's fetch rules cannot be read
- **WHEN** an origin's `robots.txt` answers 5xx or does not answer
- **THEN** the service reports `failed` with "the site's fetch rules could not be read; try again later"

### Requirement: Retries are narrow

The service SHALL retry a fetch only after a connection reset, or after a 429 or 503 whose `Retry-After` is at most 30 seconds. It SHALL retry at most three times. It SHALL NOT retry any other failure. On a personal server, the acquisition thread SHALL run the retries. On Cloud, the broker SHALL run them, as the single-use grant requires.

#### Scenario: A short throttle
- **WHEN** a site answers 503 with `Retry-After: 5`
- **THEN** the service waits 5 seconds and fetches again

### Requirement: Each route keeps a defined original

A `page-capture` route SHALL keep the raw HTML as the original and file its main text as the supplied text. An install without the page-text extractor SHALL still file the HTML original, with `text: none` where no stage can extract it — never `unclassified`. A `direct-http` route SHALL keep the file when its MIME type and magic bytes agree. The general HTML extractor SHALL stay unchanged for a page whose body is text, and SHALL find no text in any other body.

#### Scenario: A PDF address that serves HTML
- **WHEN** a document link answers 200 with an HTML page
- **THEN** the service reports `failed` because the content is not the expected document

#### Scenario: A page on an install without the page-text extractor
- **WHEN** a personal server without trafilatura fetches a page
- **THEN** the service files the HTML original and reports `saved` with `text: none`

#### Scenario: Existing HTML Sources keep their text
- **WHEN** this change is installed on a vault that holds HTML Sources
- **THEN** each existing HTML Source keeps its derived text unchanged

### Requirement: Page-text extraction is bounded

The serving process SHALL extract a page's main text only when the HTML is under a fixed byte budget sized for ordinary articles, and the page's encoding SHALL be read from the raw response bytes. The meta and paywall markers SHALL be read by parsing the whole page in the job thread, bounded by the row's cap. A page over the budget SHALL file its original with the text state its engines give, and the diagnostics SHALL name the reason.

#### Scenario: A marker deep in the page
- **WHEN** a page's paywall or reservation marker appears only after hundreds of KiB of inline CSS or JS
- **THEN** the service still answers `saved_link_only`: a paywalled or reserved page is never stored whole

#### Scenario: A page over the extraction budget
- **WHEN** a fetched page's HTML exceeds the extraction budget
- **THEN** the service files the original, reports `saved` with the text state the install's engines give, and the diagnostics name the reason

#### Scenario: A page in a legacy encoding
- **WHEN** a fetched page is encoded in cp1252 or Shift_JIS
- **THEN** the encoding is read from the raw bytes and the filed text is not garbled

### Requirement: A page is read as text

The service SHALL give the page-text extractor decoded text, never bytes. A page whose body is not text, such as one in a compressed format, SHALL file its original with `text: none`, and the service SHALL NOT unpack it.

#### Scenario: A page whose body is not text
- **WHEN** a fetched page's body is in a compressed format
- **THEN** the service files the body as it came and reports `saved` with `text: none`

### Requirement: A reading step runs once for each job

The job SHALL record that it begins to read a feed, a page's markers or a page's main text before that step runs. A job that is adopted in one of these steps SHALL NOT run the step again. The original SHALL be held before the main-text step, so the adopted job files it without supplied text and without a second fetch; when that hold has expired, the job SHALL fetch the page again and leave out the main-text step. A step that raises SHALL end as it does in an adopted job, in the same run.

#### Scenario: A restart during the main-text step
- **WHEN** the service stops while a page's main text is read, and the next start adopts the job
- **THEN** the job files the held original without supplied text, and neither fetches nor extracts again

#### Scenario: The main-text step raises
- **WHEN** the main-text step of a fetched page raises an error
- **THEN** the job files the held original without supplied text, and its diagnostics say that the main text could not be read

#### Scenario: A restart while the page's markers are read
- **WHEN** the service stops while a page's paywall and reservation markers are read, and the next start adopts the job
- **THEN** the job files a link-only Source, because nothing says whether the page may be kept whole

#### Scenario: A restart while a feed is read
- **WHEN** the service stops while a feed is read, and the next start adopts the job
- **THEN** the job answers `failed` and names one episode's address as the next step

### Requirement: A page's text is saved whole up to one stored page

The service SHALL supply a page's main text with its HTML original when the text fits on one stored page (512 KB). A longer text SHALL NOT be cut: the service SHALL file the original without supplied text, and its diagnostics SHALL say so. Where the `documents` engine runs, the text SHALL then be `pending`, and the stored text SHALL be MarkItDown's conversion of the whole body, navigation included. Where the engine does not run, the text SHALL be `none`.

#### Scenario: A long page in a Cloud account
- **WHEN** a Cloud cell without the `documents` engine fetches a page whose main text has 200,000 characters
- **THEN** the service reports `saved` with `text: ready`, and a search finds the words at the end of the page

#### Scenario: A longer text where the documents engine runs
- **WHEN** a personal server fetches a page whose main text does not fit on one stored page
- **THEN** the service reports `saved` with `text: pending`
- **AND** the stored text is later MarkItDown's conversion of the whole body, navigation included

#### Scenario: A longer text where the documents engine does not run
- **WHEN** a Cloud cell without the `documents` engine fetches a page whose main text does not fit on one stored page
- **THEN** the service reports `saved` with `text: none`, and the original holds the page

### Requirement: Each route has a default source kind

The route's pack row SHALL name its default source kind: `webpage-snapshot` for a page, `article` for a document and `audio` for audio. A caller's `source_kind` SHALL replace the default and SHALL pass the existing source kind checks.

#### Scenario: An agent passes a reserved kind
- **WHEN** an agent calls `save_source(title, url, source_kind="episode")`
- **THEN** the service answers with the existing reserved-kind refusal and fetches nothing

### Requirement: A feed is answered with its episodes

A response whose content type is an RSS or Atom feed SHALL take the `feed-list` route. The service SHALL parse it with `defusedxml`, SHALL file nothing from it, and SHALL refuse with at most five episodes, each with its title and enclosure URL. When the feed holds more, the answer SHALL give their number and how to save one of them.

#### Scenario: A feed, then one episode
- **WHEN** an agent saves a podcast feed URL
- **THEN** the service refuses and lists at most five episodes with their titles and enclosure URLs
- **AND** a following `save_source(title, enclosure_url)` takes the `direct-http` route and files the audio with the `audio` kind

### Requirement: Audio may pass more redirects

A fetch whose final response is audio SHALL be allowed up to six redirects. Every other fetch SHALL be allowed up to three. The fetcher SHALL re-validate each redirect target.

#### Scenario: A podcast enclosure behind measurement redirects
- **WHEN** an enclosure URL redirects five times and ends at an audio file
- **THEN** the service files the audio

#### Scenario: A page behind many redirects
- **WHEN** a link redirects four times and ends at an HTML page
- **THEN** the service reports `failed` for too many redirects

### Requirement: Fetches are bounded

Each vault SHALL have a small lane for pages and documents up to 25 MiB and a large lane for audio and larger documents, each running one job at a time. A vault SHALL hold at most five open jobs, and a further call SHALL answer busy with a retry hint. The service SHALL enforce the size before and during the transfer. On Cloud a vault SHALL cap its in-flight broker calls at two whatever their kind, and a job SHALL take the small or large lane only at the head, for the in-cluster copy.

#### Scenario: A sixth link
- **WHEN** a vault holds five open jobs and the agent saves another link
- **THEN** the call answers busy with a retry hint

#### Scenario: A burst of link saves on Cloud
- **WHEN** a vault's jobs hold both in-flight broker calls and another job is ready to call the broker
- **THEN** the job waits in its own thread inside the grant's window and calls when one frees, rather than holding another broker slot

#### Scenario: A podcast and a page in one vault on Cloud
- **WHEN** a vault's podcast download is in progress and the agent saves a page in the same vault
- **THEN** the page save completes while the download continues

### Requirement: The gateway signs an acquire grant for each Cloud fetch

On Cloud, the gateway SHALL sign an `acquire` grant under the same trigger as the fetch call. The grant SHALL carry the claims `v`, `aud` (`GRANT_AUDIENCE`), `jti`, `op` (`acquire`), `sub` (the cell), `url_sha256` (the SHA-256 of the exact URL string), `max_bytes` (200 MiB), `issued_ms` and `exp`, 15 minutes after `issued_ms`. The broker SHALL check `exp` only when it starts the fetch. It SHALL refuse a URL whose digest differs, and SHALL drop a fragment before it fetches.

#### Scenario: A grant for another address
- **WHEN** the cell presents an `acquire` grant for a URL other than the one it fetches
- **THEN** the broker refuses the fetch

### Requirement: An acquire grant is single-use

Each `acquire` grant SHALL be single-use, keyed on its `jti`, as today's grants are. The cell SHALL present each grant once and SHALL NOT retry with it. The broker SHALL run the narrow retries inside that one use, before the grant's window ends. The broker SHALL keep refusing a grant issued before the broker started. After a broker restart, a queued job whose grant predates the restart SHALL end `failed` with "the service restarted; call again" and a retry hint.

#### Scenario: A connection reset under one grant use
- **WHEN** the origin resets the connection during a broker fetch for an `acquire` grant
- **THEN** the broker fetches again under the same grant use, and the cell presents no grant a second time

#### Scenario: A replayed grant
- **WHEN** a cell presents an `acquire` grant whose `jti` the broker has already used
- **THEN** the broker refuses the fetch

#### Scenario: The broker restarts while a job waits
- **WHEN** the broker restarts while a cell's job waits with a grant issued before the restart
- **THEN** the job ends `failed` with "the service restarted; call again" and a retry hint

### Requirement: The service drops a URL fragment before it fetches

The service SHALL drop a URL fragment before it fetches, on the personal server and in the broker, because a fragment is never sent to the origin. The link record SHALL keep the canonical URL, as today.

#### Scenario: A link with a fragment on the personal server
- **WHEN** an agent calls `save_source(title, url)` on a personal server with `https://site.example/a#part`
- **THEN** the service fetches `https://site.example/a` and keeps the canonical URL in the link record, as today

#### Scenario: A link with a fragment on Cloud
- **WHEN** a cell asks the broker to fetch `https://site.example/a#part` under an `acquire` grant for that exact string
- **THEN** the broker matches the digest of the given string, then fetches `https://site.example/a`

### Requirement: Used acquire grants have their own bounded table

The broker SHALL keep used `acquire` grants in their own table until `exp`, apart from file grants, sized to the acquisition pools' highest start rate over the 15-minute window, starting at 16,384 records. When that table is full, the fetch SHALL end `failed` as busy, with a retry hint, and the saturation alert SHALL fire.

#### Scenario: The used-grant table is full
- **WHEN** the broker's table of used `acquire` grants is full and a cell presents a new grant
- **THEN** the fetch ends `failed` as busy with a retry hint, and file-grant fetches are unaffected

### Requirement: A cell without a grant refuses the fetch

A Cloud cell that receives a fetch call without an `acquire` grant SHALL answer `refused` with "this service cannot fetch links yet; save the text with content and keep url". The rollout SHALL ship the gateway first, then the broker, then the cells.

#### Scenario: A gateway that does not sign acquire grants
- **WHEN** a cell receives a fetch call and the gateway sent no `acquire` grant
- **THEN** the cell answers `refused` with the next step and fetches nothing

### Requirement: The broker fetches the site policy itself

The broker SHALL derive and fetch `robots.txt` and `/.well-known/tdmrep.json` for the URL's origin and for the final origin after redirects, before it reads the body. An `acquire` grant SHALL carry no other URL. A Cloud cell SHALL NOT read the final origin's policy itself; a cell has no public egress and the broker's reads stand. On both paths the row verdict SHALL run before the final policy read.

#### Scenario: A redirect to another origin
- **WHEN** a granted URL redirects to another origin
- **THEN** the broker fetches that origin's `robots.txt` and `tdmrep.json` before it reads the response's body, and the cell reads neither

#### Scenario: A redirect onto a host the setting keeps link-only
- **WHEN** a granted URL redirects onto a host whose row or override keeps only the link
- **THEN** the job ends `saved_link_only` without a site-policy read of that host

### Requirement: The broker accepts the acquire operation and its size cap

The broker SHALL accept `acquire` as its own operation, apart from `GRANT_OPERATIONS`, so a file grant is never valid for a link fetch. Only an `acquire` grant SHALL carry `max_bytes` of 200 MiB; other operations SHALL keep their cap. The cell SHALL send the matched row's `max_bytes`, and the broker SHALL enforce the smaller of it and the grant's `max_bytes` while it streams, narrowed to the row the response picks, and SHALL abort the fetch over it.

#### Scenario: A stream exceeds the row's cap
- **WHEN** an origin streams more bytes than the row's `max_bytes` and fewer than 200 MiB
- **THEN** the broker aborts the fetch and the cell reports `refused` naming the cap

### Requirement: The broker runs acquisitions apart from attachment fetches

The broker SHALL run small and large acquisitions in two pools, apart from attachment fetches, with configured sizes. The starting sizes SHALL be 8 small and 4 large slots, fleet-wide. A fetch that moves to the large pool SHALL release its small slot before it waits for a large one. It SHALL export a saturation metric for each pool, with an alert. When no slot frees before the grant's 15-minute window ends, the job SHALL end `failed` with "the service is busy; call again" and a retry hint.

#### Scenario: An attachment save while a podcast downloads
- **WHEN** one cell's acquisition streams a large episode through the broker
- **THEN** attachment fetches from that cell and other cells still get a slot

#### Scenario: A large wait frees the small slot
- **WHEN** every large slot is held and a fetch moves to the large pool
- **THEN** its small slot frees while it waits, and a page fetch still gets one

#### Scenario: The large pool stays full
- **WHEN** no large slot frees before a job's grant window ends
- **THEN** the job ends `failed` with "the service is busy; call again" and a retry hint

### Requirement: The broker caps pool slots per cell

The broker SHALL cap the pool slots one grant `sub` may hold as a backstop to the cell's own bound, with a configured size starting at 2, and SHALL answer busy with a retry hint over it. A slot moving from the small pool to the large is already counted, so the move SHALL be allowed at the cap.

#### Scenario: One cell's saves take every slot
- **WHEN** a cell's saves already hold its cap of slots and it presents another grant
- **THEN** the broker answers busy with a retry hint, and a second cell still gets a slot

### Requirement: The broker returns the origin's signals and keeps no copy

The broker SHALL return the origin status and the allow-listed headers `Retry-After`, `cf-mitigated`, `WWW-Authenticate`, `tdm-reservation`, `tdm-policy`, `Content-Type` and `Content-Length`, on success and on failure. It SHALL keep no copy after the cell pulls the bytes and SHALL share no copy between cells.

#### Scenario: An origin throttles through the broker
- **WHEN** an origin answers a broker fetch with 429 and `Retry-After`
- **THEN** the cell receives the status and the header and reports `failed` with `retry_after_ms`

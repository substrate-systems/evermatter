## MODIFIED Requirements

### Requirement: Every fetch ends in one closed outcome

The service SHALL report each fetch as one of `saved`, `saved_text_only`, `saved_link_only`, `already_saved`, `still_working`, `refused`, `failed` or `unclassified`. `saved_text_only` SHALL mean that the Source holds the work's text and not its media. The waits of a call SHALL have a bound. A fetch that has not finished SHALL return `still_working` with an acquisition ref. `read_page` on that ref SHALL return the current outcome without waiting. `saved_link_only`, `refused` and `failed` SHALL state the reason and the next step.

#### Scenario: A long fetch is followed with one read
- **WHEN** a podcast episode takes longer to fetch than the call waits
- **THEN** the call returns `still_working` with an acquisition ref
- **AND** `read_page` on the ref later returns `saved` with the Source ref

#### Scenario: A page without main text
- **WHEN** a fetched page yields no main text
- **THEN** the service files a link-only Source, keeps no HTML and reports `saved_link_only` with that reason

#### Scenario: A captioned video
- **WHEN** a personal server saves a link to a public video with captions
- **THEN** the call reports `saved_text_only` with the Source ref
- **AND** the summary says that the video file was not kept

### Requirement: The provider pack selects the route

The `link-providers` pack SHALL hold rows matched by host suffix or by content type. Each row SHALL carry a `route` from the closed set `direct-http`, `page-capture`, `feed-list`, `media-text` and `link-only`, a `max_bytes` and a default `source_kind`. Each row SHALL carry a state of `on`, `off` or `link-only` for each of the `personal`, `hosted` and `business` columns. A host row SHALL match its domain and every subdomain. Only a host row SHALL carry the route `media-text`, and the pack check SHALL refuse such a row that is `on` for a column without a supplier.

#### Scenario: A host kept to the link on a hosted cell
- **WHEN** a hosted cell receives a link to `writer.substack.com` and the `substack.com` row is `link-only` for `hosted`
- **THEN** the service saves the link and the note and reports `saved_link_only` with the row's reason

#### Scenario: A video link on a hosted cell
- **WHEN** a hosted cell receives a link to a video whose row is `media-text` and `link-only` for `hosted`
- **THEN** the service starts no resolver and reports `saved_link_only` with the row's reason

### Requirement: The service fetches honestly

Each fetch SHALL send a `User-Agent` that names Evermatter and states that it fetches for one person. Each request SHALL fetch one item and, besides it, only the `robots.txt` and `/.well-known/tdmrep.json` of the URL's origin and, after a redirect to another origin, of the final origin, read before the response body. The service SHALL NOT crawl. It SHALL honour a `robots.txt` `Disallow` for its agent token. It SHALL NOT use a person's login or cookies, solve a bot check or bypass a paywall.

The `media-text` route SHALL be exempt from the rules on the `User-Agent`, `robots.txt`, the TDM reservation and redirects, because the resolver makes its requests. It SHALL read only the one item that the person named, and it SHALL NOT use a login or cookies, solve a bot check or bypass a paywall.

#### Scenario: robots.txt disallows the agent
- **WHEN** a site's `robots.txt` disallows the Evermatter agent token for the path
- **THEN** the service does not fetch the item and reports `refused` with "the site asks not to be fetched"

#### Scenario: A video site asks for a login
- **WHEN** the site of a `media-text` link does not give the item without a login
- **THEN** the service sends no credentials, keeps the link and reports `saved_link_only`

### Requirement: Retries are narrow

The service SHALL retry a fetch only after a connection reset, or after a 429 or 503 whose `Retry-After` is at most 30 seconds. It SHALL retry at most three times. It SHALL NOT retry any other failure. On a personal server, the acquisition thread SHALL run the retries. On Cloud, the broker SHALL run them, as the single-use grant requires. On the `media-text` route the resolver SHALL repeat one request at most three times, inside the time limit of its step.

#### Scenario: A short throttle
- **WHEN** a site answers 503 with `Retry-After: 5`
- **THEN** the service waits 5 seconds and fetches again

### Requirement: Failures come from protocol signals

The service SHALL map a failed fetch to an outcome from the HTTP status and the headers `WWW-Authenticate`, `cf-mitigated` and `Retry-After`. On `direct-http` it SHALL also use the agreement of MIME type and magic bytes. It SHALL NOT read page text or error text to decide the outcome. A failure without a known signal SHALL be `unclassified` with diagnostics. A failed `media-text` read follows "A video that the site does not give is reported without a guess".

#### Scenario: A bot check
- **WHEN** a site answers 403 with `cf-mitigated: challenge`
- **THEN** the service reports `failed` with the bot-check reason and its next step, and writes nothing

#### Scenario: The site refuses automated access
- **WHEN** a site answers a page or file fetch with 403 and without `cf-mitigated`
- **THEN** the service reports `failed` with the refusal reason and its next step, and writes nothing

#### Scenario: The site has an error
- **WHEN** a site answers 503 without `Retry-After`
- **THEN** the service reports `failed` with the site-error reason and its next step, and does not retry

#### Scenario: Throttling
- **WHEN** a site answers 429 with `Retry-After: 120`
- **THEN** the service reports `failed` with `retry_after_ms` and does not retry

### Requirement: Fetches are bounded

Each vault SHALL have a small lane for pages and documents up to 25 MiB and a large lane for audio and larger documents, each running one job at a time. A vault SHALL hold at most five open link saves, and a further call SHALL answer busy with a retry hint. The service SHALL enforce the size before and during the transfer. Comments jobs SHALL have their own lane and their own limit.

#### Scenario: A sixth link
- **WHEN** a vault holds five open link saves and the agent saves another link
- **THEN** the call answers busy with a retry hint

#### Scenario: A burst of link saves on Cloud
- **WHEN** a vault's jobs hold both in-flight broker calls and another job is ready to call the broker
- **THEN** the job waits in its own thread inside the grant's window and calls when one frees, rather than holding another broker slot

#### Scenario: A podcast and a page in one vault on Cloud
- **WHEN** a vault's podcast download is in progress and the agent saves a page in the same vault
- **THEN** the page save completes while the download continues

## ADDED Requirements

### Requirement: Cloud bounds its broker calls

On Cloud a vault SHALL cap its in-flight broker calls at two whatever their kind. A job SHALL take the small or large lane only at the head, for the in-cluster copy.

#### Scenario: A third broker call
- **WHEN** two broker calls of one vault are in flight and a third job is ready
- **THEN** the third job waits until one of them ends

### Requirement: A host row may map every link form to one canonical address

A host row MAY carry `canonical_url`, `id_from` and `id_shape` together. The service SHALL take the item's id from the link with the first `id_from` entry that fits, and SHALL check it against `id_shape`. The duplicate lookup, the join on an open job, the link record and the resolver SHALL use the canonical address made from that id. The duplicate lookup SHALL also check the address as given. A link with no fitting id SHALL be saved as a link with the row's reason.

#### Scenario: Two share links to one video
- **WHEN** a person saves `https://youtu.be/ID` and later `https://www.youtube.com/watch?v=ID&t=90`
- **THEN** the second call reports `already_saved` with the first Source

#### Scenario: A channel link
- **WHEN** a person saves a link to a channel on a video host
- **THEN** the service starts no resolver and reports `saved_link_only`

### Requirement: The resolver runs apart from the service

The service SHALL check the requested host and the canonical host before a `media-text` read. Its short-lived child SHALL receive the checked item ID, canonical address, row hosts and extractor, step and limits. It SHALL accept only a direct result for that ID, and use no cookies, plugin or external configuration. Its environment SHALL hold no Evermatter setting or secret.

#### Scenario: A link that tries to steer the resolver
- **WHEN** a link carries an option or a second address beside a valid video id
- **THEN** the child receives only the canonical address made from the id

### Requirement: The service bounds each resolver read

The service SHALL end the child and the processes that it started at the time limit and when the service stops. It SHALL bound the size of the returned document and check its shape before use. When the resolver package is not installed, the service SHALL keep the link and name the package.

#### Scenario: A resolver that hangs
- **WHEN** the child does not finish in its time limit
- **THEN** the service ends it, files nothing and reports `failed` with a retry step

#### Scenario: The resolver is not installed
- **WHEN** a personal server without the resolver package receives a video link
- **THEN** it reports `saved_link_only` and names the package to install

### Requirement: One clock bounds every wait of a call

A call SHALL wait at most 25 seconds for its fetch. A call by the owner that finds the video already saved SHALL wait for an open comments job until at most 40 seconds after the call began. Both waits SHALL count from the start of the call, and neither SHALL outlast the time budget of the request.

#### Scenario: The index answers late on a repeat save
- **WHEN** the check for an earlier save uses most of the first wait, and the comments of the video are still being read
- **THEN** the reply comes at most 40 seconds after the call began, with the comments as `pending`

### Requirement: A site's words never open a section

The service SHALL find the extracted text of a page only at a heading that opens a line. A title, an uploader or a description that holds the words of a heading SHALL be stored unchanged and SHALL NOT move the extracted text.

#### Scenario: A video is named like a heading
- **WHEN** the title and the uploader of a video are both `## Extracted text`
- **THEN** the Source keeps its address, title and uploader, and its extracted text holds the captions
- **AND** a repeat save answers `already_saved`

### Requirement: The opening instructions tell an agent that links are read

The instructions that the server sends at `initialize` SHALL tell the agent to call `save_source` with the address first when the person shares a link or a video, if saving is allowed. The sentence SHALL NOT take the place of another rule that a requirement puts there. Many clients show an agent only these instructions and the tool names until it looks for a tool.

#### Scenario: A video link in a client that defers tool texts
- **WHEN** a person sends a video link and asks what the video says
- **THEN** the agent saves the link and answers from the captions, without a request to paste a transcript

### Requirement: A video save files its details and its captions

The service SHALL file the captions as one text original with timed lines, below a header that the service writes. The header SHALL give the address, the language, the date of the read, the duration, the chapters and whether the uploader or the site made the captions. The link record SHALL hold the uploader, the published date, the title and the description that the site gives.

The Source of a public video SHALL take the title that the site states.

#### Scenario: A link without a title
- **WHEN** an agent saves the link of a public video under a title that it made up
- **THEN** the Source and the reply carry the video's own title

#### Scenario: A passage is cited by time
- **WHEN** an agent searches for a phrase that the captions hold
- **THEN** the match names the Source and the time of the phrase

### Requirement: The captions are in the video's own language when it has them

The service SHALL take the uploader's track in the video's language first, then the automatic track of the video's original language, and only then another track of the uploader. It SHALL NOT ask the site to translate a track, and it SHALL NOT take a live-chat replay for captions. The header SHALL say when the track is not in the video's language and when that language is unknown.

#### Scenario: A video dubbed into other languages
- **WHEN** a video in English lists automatic tracks for its English audio and for its dubbed audio
- **THEN** the service files the English track

#### Scenario: Only translated subtitles from the uploader
- **WHEN** a video in English has a Spanish track from the uploader and an automatic English track
- **THEN** the service files the automatic English track

#### Scenario: A video whose language is unknown
- **WHEN** nothing marks the original audio, and the video has several original automatic tracks and no track from the uploader
- **THEN** the service files no captions and does not pick one of them

### Requirement: A video without captions keeps its details

When no captions could be read, the service SHALL file its details as a `citation-record` and report `saved_link_only`. That Source SHALL NOT count as holding the content. A later save of the link SHALL read the video again, unless its comments are still being read, and SHALL file the captions when they exist by then. When there are still none, the service SHALL return the earlier Source and give the details in the reply.

#### Scenario: A video without captions
- **WHEN** a video has no caption track
- **THEN** the Source holds its title, uploader, date and description
- **AND** the reply says that no captions could be read, not that the video has none

#### Scenario: A video without captions that is not public
- **WHEN** a video has no caption track and the site does not state that it is public
- **THEN** the Source holds the address and none of the details, and the discussion page is owner-only
- **AND** another caller who asks for that address gets the same parts as for a video that nobody saved

#### Scenario: Captions that arrive later
- **WHEN** a video was saved without captions and the person saves the link again after the site added them
- **THEN** the service files a Source with the captions and reports `saved_text_only`

### Requirement: A video that the site does not give is reported without a guess

When the resolver reports a 429, a server error or no network as the cause, reaches its time limit or returns a malformed answer, the service SHALL file nothing and report `failed`. On any other resolver error it SHALL keep the link and report `saved_link_only`, with a reason that says that the service could not get the video now and SHALL NOT state why. The resolver's message SHALL appear only in diagnostics.

#### Scenario: A rate limit with an HTTP status
- **WHEN** the resolver fails because the site answered 429
- **THEN** the service files nothing and reports `failed`

#### Scenario: An answer that the service cannot tell apart
- **WHEN** the site answers with a bot check inside a normal response
- **THEN** the service keeps the link, and its reason does not say that the video is private or removed

### Requirement: Comments follow the save as their own job

After a `media-text` read that returned the video's details, the service SHALL read the comments in a separate job. The job SHALL NOT delay the first reply or a page save. It SHALL file a discussion and link the Source after any queued save lands. The discussion SHALL carry the Source's access restrictions and use visibility from its own comments read.

#### Scenario: A page save while comments load
- **WHEN** a comments job is running and a person saves a web page
- **THEN** the page save does not wait for the comments job

#### Scenario: A queued save
- **WHEN** the save of the Source was queued and lands later
- **THEN** the comments job then runs and its page reaches that Source

#### Scenario: The video is unlisted when the discussion is read
- **WHEN** the first read identified a public video but the comments read does not confirm public visibility
- **THEN** the discussion is kept for the owner

#### Scenario: The owner classifies the Source while filing waits
- **WHEN** a discussion save must retry after the owner changed a Source's sensitivity
- **THEN** the Evidence write checks the Source's current restrictions before filing

#### Scenario: An address has more Sources than the write can check
- **WHEN** the current catalogue has more candidates than the guarded write can check
- **THEN** the discussion is kept for the owner without opening the candidate pages under the write guard

### Requirement: A comments job repeats no finished step

The job SHALL keep the comments it read until it has filed them. A restart SHALL continue from the last completed step. One address SHALL have at most one open comments job. A repeat save SHALL reuse a readable discussion. It SHALL attach a replacement for a missing or damaged dataset it filed using the Source revision it checked. It SHALL preserve a newer owner edit.

#### Scenario: A restart after the read
- **WHEN** the service restarts after the job read the comments and before it filed them
- **THEN** the next start files the same comments without another read of the site

#### Scenario: A restart while the filed page cannot be read
- **WHEN** the service restarts after it filed the comments, the upload hold has expired and the page cannot be read yet
- **THEN** the job waits until it can read the page, uses it, and one discussion page exists

#### Scenario: Two apps save one video
- **WHEN** two of the owner's apps save the same video while its comments load
- **THEN** both replies list `comments` as `pending`, and one discussion page exists

#### Scenario: A restart before the pointer
- **WHEN** the service restarts after it filed the discussion page and before it wrote the pointer
- **THEN** the next start writes the pointer, and one discussion page exists

### Requirement: Comments jobs are bounded

Each vault SHALL read the comments of one video at a time, for at most 11 minutes, and SHALL hold at most 20 comments jobs open. A save above that limit SHALL still succeed and SHALL list `comments` as `not_fetched` with that reason.

#### Scenario: Many links at once
- **WHEN** 20 comments jobs are open and a person saves another video
- **THEN** the video's captions are saved
- **AND** the reply says why its comments were not asked for

### Requirement: A discussion states how much it holds

The job SHALL keep at most the owner's comment limit, or 1,000 when the owner set none, and at most five replies in each thread. The discussion file SHALL state both limits, the number kept and the count that the site states. It SHALL NOT present the number read as the site's count.

#### Scenario: A video with more comments than the limit
- **WHEN** the site states 5,000 comments and the limit is 1,000
- **THEN** the discussion file holds at most 1,000 comments and states 5,000
- **AND** the `comments` part gives both counts

### Requirement: The state of the parts never fails its reply

The parts of a video are an addition to the reply of a save, an address lookup and a page read. When a Source, the address record or the index cannot be read, the reply SHALL stand whole with `parts_unchecked` and what to do. It SHALL NOT show another state instead. A fault in writing the address record SHALL NOT change the outcome of a save, and SHALL NOT stop a later save from asking again.

#### Scenario: The state of the parts cannot be read
- **WHEN** a video is stored, and its Source, its address record or the index cannot be read
- **THEN** a lookup of its address and a read of its page answer in full with `parts_unchecked`, and without `parts`

#### Scenario: The request for comments cannot be written
- **WHEN** a save files a video and the address record cannot be written
- **THEN** the reply says that the video is saved
- **AND** the next save of the link, with the record writable again, brings the comments

#### Scenario: A failed read cannot be noted
- **WHEN** the read of a video fails and the address record cannot be written
- **THEN** the reply keeps its outcome and the cause of the failed read

#### Scenario: A page holds an address that does not parse
- **WHEN** an agent reads a page whose `url` is not a valid address
- **THEN** the read returns the page, without parts

### Requirement: A reply states each part of a saved video

The reply of a `media-text` save, its acquisition ref, the `sources.by_url` reply and a full read of the video's Source SHALL list the parts `captions` and `comments`. Each SHALL carry one state from `present`, `pending`, `failed`, `unavailable` and `not_fetched`. `present` SHALL mean that the part can be read now. `unavailable` SHALL mean that the site states that there are none. `failed` SHALL give its reason and the next call.

#### Scenario: The first reply
- **WHEN** a video with captions is saved and its comments are still loading
- **THEN** the reply lists `captions` as `present` and `comments` as `pending`
- **AND** `read_page` on the Source returns the caption text

#### Scenario: Captions above the supplied-text limit
- **WHEN** the captions are longer than the service accepts as supplied text
- **THEN** `captions` reads `pending` until the stored file is extracted, and `present` after that

#### Scenario: No comments came back
- **WHEN** the site states 5,000 comments and the read brings none
- **THEN** `comments` reads `failed`, and saving the link again asks for them again

### Requirement: A part's state outlives its record and respects access

A stored part SHALL stay `present` after the record of its job expires. A caller who may not read a part SHALL see it as `not_fetched`.

#### Scenario: A caller who may not read the discussion
- **WHEN** a Source's discussion page is withheld from the caller
- **THEN** `comments` reads `not_fetched`, and a save by that caller files no second discussion page

#### Scenario: An old record
- **WHEN** the job record of a save has expired and the Source has a discussion page
- **THEN** `sources.by_url` lists `comments` as `present` and says that the counts are in the discussion file

### Requirement: Saving the link again fetches missing comments

When a Source holds the content of a `media-text` link and its `comments` part is `failed`, `not_fetched` or `pending` with no running job, a save of that link SHALL report `already_saved` and open one comments job for that Source. It SHALL file no second Source.

#### Scenario: Comments failed the first time
- **WHEN** the comments job failed and the person saves the same link again
- **THEN** the reply is `already_saved` with `comments` as `pending`, or as `present` when the job ends while the call waits
- **AND** the comments reach the first Source

#### Scenario: The comments are still being read
- **WHEN** the owner saves the same link again while its comments job is open
- **THEN** the call waits for the job for a bounded time and lists `comments` as `present` when it ends in that time

#### Scenario: The comments of a video without captions are still being read
- **WHEN** the owner saves the link of a video without captions again while its comments are `pending` and their job runs
- **THEN** the call waits for the job for a bounded time, reports `saved_link_only` with the earlier Source and does not read the video again

#### Scenario: A later chat has no link
- **WHEN** an agent finds the Source of a saved video by search and reads the page
- **THEN** the reply lists the parts, with the call that reads the comments

#### Scenario: The comments can be read
- **WHEN** a reply lists `comments` as `present`
- **THEN** the part carries the whole call that reads the comments on the surface that answers, most liked first
- **AND** the part says that a fact which only a comment gives is a viewer's claim

## MODIFIED Requirements

### Requirement: Every fetch ends in one closed outcome

The service SHALL report each fetch as one of `saved`, `saved_text_only`, `saved_link_only`, `already_saved`, `still_working`, `refused`, `failed` or `unclassified`. `saved_text_only` SHALL mean that the Source holds the work's text and not its media. The call SHALL wait at most 10 seconds. A fetch that has not finished SHALL return `still_working` with an acquisition ref. `read_page` on that ref SHALL return the current outcome without waiting. `saved_link_only`, `refused` and `failed` SHALL state the reason and the next step.

#### Scenario: A long fetch is followed with one read
- **WHEN** a podcast episode takes longer than 10 seconds to fetch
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
- **WHEN** the site of a `media-text` link answers that the item needs a login
- **THEN** the service sends no credentials and reports `saved_link_only` with the site's reason

## ADDED Requirements

### Requirement: A host row may map every link form to one canonical address

A host row MAY carry `canonical_url`, `id_from` and `id_shape` together. The service SHALL take the item's id from the link with the first `id_from` entry that fits, and SHALL check it against `id_shape`. The duplicate lookup, the join on an open job, the link record and the resolver SHALL use the canonical address made from that id. The duplicate lookup SHALL also check the address as given. A link with no fitting id SHALL be saved as a link with the row's reason.

#### Scenario: Two share links to one video
- **WHEN** a person saves `https://youtu.be/ID` and later `https://www.youtube.com/watch?v=ID&t=90`
- **THEN** the second call reports `already_saved` with the first Source

#### Scenario: A channel link
- **WHEN** a person saves a link to a channel on a video host
- **THEN** the service starts no resolver and reports `saved_link_only`

### Requirement: The resolver runs apart from the service

The service SHALL run each `media-text` read in a short-lived child process. The child SHALL receive only the canonical address, the row's extractor name, the step and its limits. It SHALL run no other extractor, plugin or configuration, and it SHALL use no cookies. Its environment SHALL hold no Evermatter setting or secret.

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

### Requirement: A video save files its details and its captions

The service SHALL file the captions as one text original with timed lines, below a header that the service writes. The header SHALL give the address, the language, the date of the read, the duration, the chapters and whether the uploader or the site made the captions. The link record SHALL hold the uploader, the published date, the title and the description that the site gives.

#### Scenario: A passage is cited by time
- **WHEN** an agent searches for a phrase that the captions hold
- **THEN** the match names the Source and the time of the phrase

### Requirement: The captions are in the video's own language

The service SHALL take the uploader's track first, and otherwise the automatic track of the video's original language. It SHALL NOT request a translated track.

#### Scenario: A video dubbed into other languages
- **WHEN** a video in English lists automatic tracks for its English audio and for its dubbed audio
- **THEN** the service files the English track

### Requirement: A video without readable captions keeps what it has

When the video has no captions, the service SHALL file the details and report `saved_link_only`. When the site states that the item is not available, the service SHALL file the link and give the site's words as the reason. When the site limits the rate or does not answer, the service SHALL file nothing and report `failed`.

#### Scenario: A rate limit
- **WHEN** the site answers the resolver with status 429
- **THEN** the service files nothing and reports `failed` with the time to try again

#### Scenario: A video without captions
- **WHEN** a video has no caption track
- **THEN** the Source holds its title, uploader, date and description
- **AND** the reply says that the video has no captions

### Requirement: Comments follow the save as their own job

After it files a `media-text` Source, the service SHALL read the item's comments in a separate job with its own lane and ref. The job SHALL NOT delay the first reply or a page save. It SHALL file the comments as a discussion page and then write the Source's `discussion` pointer. A restart SHALL continue the job without a second page or a second Source.

#### Scenario: A restart while comments load
- **WHEN** the service restarts after it filed the discussion page and before it wrote the pointer
- **THEN** the next start writes the pointer, and one discussion page exists

#### Scenario: A page save while comments load
- **WHEN** a comments job is running and a person saves a web page
- **THEN** the page save does not wait for the comments job

### Requirement: A discussion states how much it holds

The job SHALL keep at most the owner's comment limit, or 1,000 when the owner set none, and at most five replies in each thread. The discussion file SHALL state the limit, the number kept and the count that the site states. It SHALL NOT present the number read as the site's count.

#### Scenario: A video with more comments than the limit
- **WHEN** the site states 5,000 comments and the limit is 1,000
- **THEN** the discussion file holds at most 1,000 comments and states 5,000
- **AND** the part reads `partial` with both counts

### Requirement: A reply states each part of a saved item

The reply of a `media-text` save, its acquisition ref and `sources.by_url` SHALL list the parts `details`, `captions`, `comments` and `media`. Each part SHALL carry one state from `present`, `partial`, `pending`, `failed`, `unavailable` and `not_fetched`. A part that is `failed` or `unavailable` SHALL give its reason, and `failed` SHALL name the next call. A stored part SHALL keep its state after the job record expires. A caller who may not read a part SHALL see it as `not_fetched`.

#### Scenario: The first reply
- **WHEN** a video with captions is saved and its comments are still loading
- **THEN** the reply lists `captions` as `present`, `comments` as `pending` and `media` as `not_fetched`

#### Scenario: An old record
- **WHEN** the job record of a save has expired and the Source has a discussion page
- **THEN** `sources.by_url` still lists `comments` as `present` or `partial`

### Requirement: Saving the link again fetches missing comments

When a Source holds the content of a `media-text` link and its `comments` part is `failed` or `not_fetched`, a save of that link SHALL report `already_saved` and open one comments job for that Source. It SHALL file no second Source.

#### Scenario: Comments failed the first time
- **WHEN** the comments job failed and the person saves the same link again
- **THEN** the reply is `already_saved` with `comments` as `pending`
- **AND** the comments reach the first Source

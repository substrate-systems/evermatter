## ADDED Requirements

### Requirement: The Resolver Marks A Withheld Video

When the site withholds a video, the resolver child SHALL answer with the details that the site gave and the mark `withheld`. It SHALL take the mark from the extractor's own refusal, never from the stream list or the words of a message. Captions in the same answer SHALL be used. A link save of a withheld video SHALL keep its outcome, its details and its comments job, with a reason that says that the video could not be read now.

#### Scenario: A withheld video is saved
- **WHEN** a person saves the link of a video that the site withholds, and the answer holds its title
- **THEN** the service reports `saved_link_only`, files the details and opens the comments job
- **AND** the reason says that the video could not be read now

#### Scenario: A withheld video with stream entries
- **WHEN** the extractor refuses a video and its answer still lists preview images as streams
- **THEN** the answer carries the mark `withheld`

#### Scenario: A video that only lacks captions
- **WHEN** the site gives a video without a caption list, and the extractor does not refuse it
- **THEN** the answer carries no mark

## MODIFIED Requirements

### Requirement: The resolver runs apart from the service

The service SHALL check the requested and canonical hosts before a `media-text` read. Its short-lived child SHALL receive only the checked item ID, canonical address, row hosts and extractor, step and limits, or the checked request of a `search` step. It SHALL accept only a direct result for that ID, or the flat listing of that search. It SHALL use no cookies, plugin or external configuration, and its environment SHALL hold no Evermatter setting or secret.

#### Scenario: A link that tries to steer the resolver
- **WHEN** a link carries an option or a second address beside a valid video id
- **THEN** the child receives only the canonical address made from the id

#### Scenario: A search step
- **WHEN** the service runs a `search` step
- **THEN** the child receives a page kind with a checked query or channel id, and no address from the caller

### Requirement: The service fetches honestly

Each fetch SHALL send a `User-Agent` that names Evermatter and states that it fetches for one person. Each request SHALL fetch one item and, besides it, only the `robots.txt` and `/.well-known/tdmrep.json` of the URL's origin and, after a redirect to another origin, of the final origin, read before the response body. The service SHALL NOT crawl. It SHALL honour a `robots.txt` `Disallow` for its agent token. It SHALL NOT use a person's login or cookies, solve a bot check or bypass a paywall.

The `media-text` route SHALL be exempt from the rules on the `User-Agent`, `robots.txt`, the TDM reservation and redirects, because the resolver makes its requests. It SHALL read only the one item that the person named, or, for a `search_public_transcripts` call that a person's question started, a bounded number of videos that the site's own search or one channel's listing named. It SHALL NOT follow a link in a page, a description or a caption, SHALL NOT read on a schedule, and SHALL NOT use a login or cookies, solve a bot check or bypass a paywall.

#### Scenario: robots.txt disallows the agent
- **WHEN** a site's `robots.txt` disallows the Evermatter agent token for the path
- **THEN** the service does not fetch the item and reports `refused` with "the site asks not to be fetched"

#### Scenario: A video site asks for a login
- **WHEN** the site of a `media-text` link does not give the item without a login
- **THEN** the service sends no credentials, keeps the link and reports `saved_link_only`

#### Scenario: A question about a video maker
- **WHEN** a `search_public_transcripts` call reads captions for a topic
- **THEN** the route reads at most the call's bound of videos, each named by the site's search or the channel's listing
- **AND** it opens no address that a page, a description or a caption holds

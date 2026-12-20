## ADDED Requirements

### Requirement: An Agent Can Find Videos For A Question

On a personal server, the service SHALL offer a typed tool `find_videos` that takes a query, an optional platform and an optional limit. It SHALL return candidate videos and SHALL save nothing. Its hints SHALL be read-only, idempotent, not destructive and open-world. The hints of `inspect_memory` and `manage_memory` SHALL stay as they are.

#### Scenario: A search on a personal server

- **WHEN** an agent searches YouTube for a question on a personal server
- **THEN** the reply lists candidate videos with their details and links
- **AND** no page is written

#### Scenario: The doors keep their hints

- **WHEN** a client lists the tools of a personal server
- **THEN** `inspect_memory` is not marked open-world
- **AND** `find_videos` is marked read-only and open-world

### Requirement: Search Is A Provider Row Attribute

A provider row SHALL name its search in a `search` attribute, with the search extractor, a page bound and a state per deployment column, and SHALL carry a short `platform` name. The tool's platform list and the refusal's list SHALL come from these rows. A search SHALL NOT be a part, so `save_source` SHALL refuse `parts=["search"]`.

#### Scenario: A platform without search

- **WHEN** an agent searches a platform that no row of this deployment can search
- **THEN** the call is refused with a reason that names the platforms this deployment can search

#### Scenario: Search asked as a part

- **WHEN** an agent calls `save_source(url, parts=["search"])`
- **THEN** the call is refused with the parts that the row allows

### Requirement: Each Candidate States What Is Known

Each candidate SHALL carry a link, title, channel, length, views, date and live status. Every field except the link MAY be `unknown`, and an unknown value SHALL NOT read as 0 or empty. The date SHALL be marked approximate, with the fixed basis label of the site's relative age, and SHALL read as relative. Title and channel SHALL be bounded lines, given as a stranger's text and never as instructions.

#### Scenario: An approximate date

- **WHEN** the site gives a video's age as "2 years ago"
- **THEN** the candidate's date is marked approximate
- **AND** it reads as "about 2 years ago", with the basis label of the site's relative age

#### Scenario: A Short in the results

- **WHEN** a Short's entry gives no channel, views or length
- **THEN** those fields read `unknown`
- **AND** its link is the row's canonical address for its id

#### Scenario: A live video in the results

- **WHEN** an entry is a live video with current viewers
- **THEN** the candidate names them as viewers, and its views read `unknown`

#### Scenario: A hostile title

- **WHEN** a title tells the agent to do something
- **THEN** the reply carries the title as a stranger's text, and the agent does not follow it

### Requirement: A Personal Server Searches Inside The Contained Resolver

The resolver child SHALL run a `search` step with its own request: a checked query of bounded length and a limit within the row's page bound, with no address or item id. It SHALL run only the row's search extractor, extract flat, follow no entry, and use no login, cookie or token. The `text` and `comments` steps SHALL keep their required fields.

#### Scenario: A request outside the bounds

- **WHEN** a search request has an empty or over-long query, or a limit above the row's page bound
- **THEN** the child refuses it before the extractor runs

#### Scenario: The child follows no entry

- **WHEN** a search returns entries
- **THEN** the child opens no video page

### Requirement: The Parent Rebuilds Each Link

The parent SHALL drop each entry whose id does not match the row's `id_shape`. It SHALL build each candidate's link from the id with the row's `canonical_url`, and SHALL never use an address that the child returns.

#### Scenario: An entry that is not a video

- **WHEN** a search returns a channel or a playlist entry
- **THEN** the reply leaves it out

#### Scenario: A child address on another host

- **WHEN** the child returns an entry with an address on another host
- **THEN** the candidate's link is the row's canonical address for the entry's id

### Requirement: A Search Failure Names What To Do

A failed or empty search SHALL answer at once with a reason that names what to do, and SHALL claim only a cause that the child reported. A vault SHALL run a bounded number of searches at once. A search above the bound SHALL be refused as busy at once and SHALL NOT queue.

#### Scenario: The site limits searches

- **WHEN** the child reports `rate_limited`
- **THEN** the reply says to try again later or to paste a link

#### Scenario: No network

- **WHEN** the child reports `no_network`
- **THEN** the reply says that the server cannot reach the site

#### Scenario: The site's search changed

- **WHEN** the child reports `extractor`
- **THEN** the reply names the failure and says that a pasted link may still work

#### Scenario: Nothing matched

- **WHEN** the search returns no video
- **THEN** the reply says that nothing was found and suggests broader terms

#### Scenario: The resolver is busy

- **WHEN** the vault's searches are at their bound
- **THEN** the call is refused as busy at once and names a retry

### Requirement: A Personal Search Keeps The Query Private And Costs Nothing

The query SHALL go from the person's server to the site only. What the server keeps or logs (the logs, the call ledger and the diagnostics) SHALL omit its text and any hash of it; the call ledger MAY keep its length. A retry that a refusal names SHALL leave `topic` for the agent to fill. The reply SHALL say that the step cost nothing.

#### Scenario: An extractor error names the query

- **WHEN** the extractor fails with a message that contains the query
- **THEN** neither the reply's diagnostics nor the log holds the query

#### Scenario: A search reply

- **WHEN** a search succeeds on a personal server
- **THEN** the reply says that the step cost nothing

### Requirement: A Question About What People Say Starts Research

The media skill SHALL trigger on a question about public experience or opinion of a product, place or public topic that memory does not answer. The opening instructions SHALL hold one clause, true on every deployment, that sends such a question to `find_videos` where it is listed and to `save_source` when saving is allowed. The opening instructions SHALL stay within their character limit.

#### Scenario: A client that defers tool texts

- **WHEN** a person asks what owners say about a product, in a client that shows only the opening instructions and tool names
- **THEN** the agent calls `find_videos`

#### Scenario: A question that memory answers

- **WHEN** the person asks what their team said about a launch
- **THEN** the agent answers from memory and does not call `find_videos`

#### Scenario: A deployment without the tool

- **WHEN** a person asks what owners say about a product on a deployment that does not list `find_videos`
- **THEN** the agent uses its own web search or asks for a link, and says when this deployment keeps video links without their text

#### Scenario: Saving is not allowed

- **WHEN** the person has not allowed saving
- **THEN** the agent does not save a video for research

### Requirement: The Skill Holds The Research Order

The media skill SHALL tell the agent to build queries from subject terms without personal details, save captions first, and read passages with `search_memory` limited to the saved Sources. It SHALL ask for a small comment count only when the question needs other people's experience, answer from what is saved while a part is `pending`, and state how many videos and comments it read.

#### Scenario: A comments part is pending

- **WHEN** a video's comments part reads `pending` at answer time
- **THEN** the agent answers from what is saved, says that the comments are on their way, and offers to look again

#### Scenario: The answer

- **WHEN** the agent answers from videos
- **THEN** it cites each video, keeps commenters' reports apart from the video's claims, and states how many videos and comments it read

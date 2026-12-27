## ADDED Requirements

### Requirement: An Agent Can Find Videos For A Question

On a personal server, the service SHALL offer a typed tool `search_public_transcripts` that takes a topic, or a link with a minute, and optionally a maker, `read`, a platform and a limit. It SHALL return passages, or candidate videos when `read` is false, and SHALL write nothing to the vault. Its hints SHALL be read-only, idempotent, not destructive and open-world. The hints of `inspect_memory` and `manage_memory` SHALL stay as they are.

#### Scenario: A search on a personal server

- **WHEN** an agent searches YouTube for a question on a personal server with `read=false`
- **THEN** the reply lists candidate videos with their details and links
- **AND** no page is written

#### Scenario: The doors keep their hints

- **WHEN** a client lists the tools of a personal server
- **THEN** `inspect_memory` is not marked open-world
- **AND** `search_public_transcripts` is marked read-only and open-world

### Requirement: Search Is A Provider Row Attribute

A provider row SHALL name its search in a `search` attribute, with an extractor and an address template per page kind, the shapes of a channel id and a handle, a page bound and a state per deployment column, and SHALL carry a short `platform` name. The tool's platform list and the refusal's list SHALL come from these rows. A search SHALL NOT be a part, so `save_source` SHALL refuse `parts=["search"]`.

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

The resolver child SHALL run a `search` step with its own request: a page kind of a closed set, a limit from 1 to 50, and, as the kind needs, a checked query of bounded length and a channel id that matches the row's shape. It SHALL take no address from the caller. It SHALL run only the row's extractor for that kind, extract flat, follow no entry, and use no login, cookie or token. The `text` and `comments` steps SHALL keep their required fields.

#### Scenario: A request outside the bounds

- **WHEN** a search request has an empty or over-long query, or a limit above 50
- **THEN** the child refuses it before the extractor runs

#### Scenario: The child follows no entry

- **WHEN** a search returns entries
- **THEN** the child opens no video page

### Requirement: The Parent Rebuilds Each Link

The parent SHALL drop each entry whose id does not match the shape for the listing's page kind. It SHALL build each candidate's link from the id with the row's `canonical_url`, and SHALL never use an address that the child returns.

#### Scenario: An entry that is not a video

- **WHEN** a video listing returns a channel or a playlist entry
- **THEN** the reply leaves it out

#### Scenario: A child address on another host

- **WHEN** the child returns an entry with an address on another host
- **THEN** the candidate's link is the row's canonical address for the entry's id

### Requirement: A Maker Is Found By The Name A Person Uses

`search_public_transcripts` SHALL accept a maker as a name, a nickname, a handle or a channel link. It SHALL use the site's own channel search, no list of nicknames, and SHALL NOT open an address that the caller gave. The candidates SHALL be the results of a search inside the channel for the whole topic and one for its first words, then the maker's newest uploads.

#### Scenario: A nickname

- **WHEN** an agent calls `search_public_transcripts` with a nickname that the site's channel search resolves
- **THEN** the reply names the channel that was used and marks it as a guess
- **AND** the candidates come from that channel only

#### Scenario: No such maker

- **WHEN** no channel matches the name
- **THEN** the reply says so and says that no video was read

### Requirement: A Listing That Finds Nothing Is Named

The reply to a search SHALL name each listing of the site that failed or found nothing, and SHALL tell the two apart. When no search inside a maker's channel found a video, it SHALL say that the videos are the maker's recent uploads and not hits.

#### Scenario: Extra words in the topic

- **WHEN** the search inside the channel finds nothing for the whole topic and finds videos for its first words
- **THEN** those videos come before the maker's newest uploads
- **AND** the reply says that the search for the whole topic found nothing

#### Scenario: No hit in the channel

- **WHEN** neither search inside the channel finds a video
- **THEN** the reply says that its videos are the maker's recent uploads and not hits

### Requirement: The Newest Statement Is Named By What Was Compared

For a maker, the reply SHALL point to the newest dated passage among those that match the most words of the topic, and SHALL say that this is what it compared. Two forms of one word SHALL count once, and a word that is too common to make a passage count SHALL NOT count here.

#### Scenario: An older passage holds a common word too

- **WHEN** the topic is "price of ram", "of" is too common, and an older and a newer passage both hold "price" and "ram"
- **THEN** the reply points to the newer passage, also when only the older one holds "of"

### Requirement: A Plain Name Is A Guess

A plain name SHALL take the listed channel whose handle equals it, else the first channel that the site's search lists. The reply SHALL mark it as a guess and offer the others. An equal channel name SHALL get no preference. A given handle SHALL take only the channel with that handle. A valid id in a channel link of the row's hosts SHALL be used directly.

#### Scenario: The exact handle is not first

- **WHEN** an agent gives a handle with `@`, and the channel search lists another channel before the one with that handle
- **THEN** the channel with that handle is used

#### Scenario: A small channel carries the nickname as its name

- **WHEN** an agent gives a plain nickname, and a channel further down the results has exactly that name
- **THEN** the first channel is used and marked as a guess
- **AND** the reply offers the others with their handles and follower counts

#### Scenario: A link with a channel id

- **WHEN** an agent gives a channel link of the row's host that holds a valid channel id
- **THEN** that channel is used without a channel search

### Requirement: Passages Are Read Without Saving

Unless `read` is false, `search_public_transcripts` SHALL read the captions of a bounded number of candidates and return passages, each with its video, channel, date, minute and a link to that minute. The captions SHALL stay in bounded, disposable server state, outside the vault, search and recall.

#### Scenario: What a maker said

- **WHEN** an agent asks for a topic from a maker, and one of the maker's recent videos speaks of it under a title that does not name it
- **THEN** a passage from that video is returned with a link to its minute
- **AND** no page is written

#### Scenario: Reading around a passage

- **WHEN** an agent names a video and a minute
- **THEN** the reply holds the words around that minute with their times

#### Scenario: The time bound comes first

- **WHEN** the call's time bound ends before every candidate is read
- **THEN** the reply holds what was read and names what is left
- **AND** the same call goes on without reading a video twice

### Requirement: Saved And Public Transcripts Are Both Searched

The tool description, the opening instructions and the media skill SHALL send a question about what somebody said to `search_memory` and, for what is missing or may be newer, to `search_public_transcripts`. No text for a person SHALL promise which of the two comes first. `search_public_transcripts` SHALL NOT search memory, and `search_memory` SHALL NOT send a query to a site.

#### Scenario: The answer is already saved

- **WHEN** a person asks what a maker said, and a saved video's transcript answers it
- **THEN** the agent answers from the saved transcript with its minute
- **AND** it says so when it also searched public videos for something newer

#### Scenario: A question about the person's own call

- **WHEN** a person asks what was agreed in a call
- **THEN** the agent searches memory and calls no public search

### Requirement: A Public Search Sends The Agent Back To Memory

The reply to a search that found videos SHALL say that only a public site was searched, and SHALL ask the agent to search memory for the maker and the topic before it answers, unless it did so for this question. The reply SHALL NOT say whether memory holds such a recording.

#### Scenario: The agent began with the public search

- **WHEN** an agent calls the public search first, and the person has saved a recording of the same maker
- **THEN** the reply asks for a search of memory before the answer
- **AND** the answer names what the person saved apart from what the public search found

### Requirement: A Returned Video Names Its Saved Source

Each returned passage and candidate SHALL name the saved Source of its video when the caller may read one. A reply SHALL NOT claim that a video is not saved.

#### Scenario: A returned video is saved

- **WHEN** a passage comes from a video that the person saved before
- **THEN** the passage names the saved Source
- **AND** a Source that the caller may not read is not named

#### Scenario: A reply with many videos

- **WHEN** a reply returns several videos
- **THEN** one lookup in the index of saved addresses answers for all of them

#### Scenario: The index cannot answer

- **WHEN** the index of saved addresses cannot answer
- **THEN** the reply names no Source and does not say that the video is not saved

### Requirement: Passages Are Matched By The Topic's Words

A passage that holds any word of the topic SHALL count, and rarer words SHALL weigh more. Once four videos are read, a word that most of their passages hold SHALL NOT make a passage count, unless every word of the topic is that common. The reply SHALL say that the order is a word match, and SHALL name the words that did not match as written and the words that were too common. No list of common words SHALL live in code.

#### Scenario: The maker uses another word

- **WHEN** one of the topic's words matches in no video read
- **THEN** the reply names that word as not matched, so the agent can try another

#### Scenario: A common word in the topic

- **WHEN** the topic holds "of", and nearly every passage of the videos read holds it too
- **THEN** a passage that holds only "of" does not count
- **AND** when the other word of the topic matches nowhere, the reply gives no passage and says that the videos do hold "of"

### Requirement: A Reply Claims What Matched, Not What Was Said

The search compares words as they are written. When a topic word does not match, the reply SHALL say that it did not match as written, and SHALL NOT say or imply that nobody said it. In a script without spaces, a topic word SHALL be looked for inside the text, and a word of another script inside that text SHALL count as a word of its own.

#### Scenario: Captions that spell a name differently

- **WHEN** the topic is "wifi" and the captions write "Wi-Fi"
- **THEN** the reply says that no passage matches as written and that this does not show that nobody spoke of it, and advises another spelling

#### Scenario: A topic written without spaces

- **WHEN** the topic is one run of a script without spaces, and the videos hold its words apart from each other
- **THEN** the reply makes no claim about what was said, and advises a space between whole words

### Requirement: The Owner's Override Turns The Search Off

When the owner turns the row's route or a host that the search opens off or to link-only, the server SHALL NOT list `search_public_transcripts` and SHALL refuse a call to it before any request.

#### Scenario: The site is turned off

- **WHEN** the owner's setting turns the site's host off and an agent calls `search_public_transcripts`
- **THEN** the call is refused and the site receives no request

### Requirement: Strangers' Captions Cost A Bounded Amount

The server SHALL bound the captions that it keeps of one video, the words of one reply and the time that it looks for passages, whatever the captions hold. A reply SHALL name what a bound left out. Hidden characters SHALL NOT reach the reply. The server SHALL bound how many calls read at once, and SHALL refuse one more as busy at once.

#### Scenario: Very long captions

- **WHEN** a video's captions hold megabytes of text in one minute and the agent reads around that minute
- **THEN** the reply holds a bounded part of them and says that there is more

### Requirement: An Unread Video Is Never Silence

A reply that read captions SHALL state how many videos were read, the dates they span, and each unread video with its reason. It SHALL NOT say that nothing was said. A withheld video SHALL NOT read as missing captions. The server SHALL read a video twice before it reads as one without captions. A read without words SHALL NOT replace kept words. It SHALL NOT use a login or cookie.

#### Scenario: The site gives only some videos

- **WHEN** the site does not give two of the candidates and no passage in the others holds a word of the topic
- **THEN** the reply says that no passage in the videos read matches it as written, and names the two videos as not readable now

#### Scenario: A withheld video that shows preview images

- **WHEN** the site withholds a video, and the answer still lists stream entries and no captions
- **THEN** the video reads as not readable now, not as a video without captions

### Requirement: A Refusing Site Is Left Alone

After a bounded run of withheld videos, or at the first rate limit, the server SHALL stop asking, SHALL name the rest as not asked, and SHALL ask those first in the next call. Only a video that gives captions SHALL start the run again. A video that the site gives only to some people, by its own mark, SHALL count neither for nor against it.

#### Scenario: The next call after a stop

- **WHEN** a call stopped after a run of withheld videos and the agent calls again
- **THEN** the videos that were not asked come before the withheld ones

#### Scenario: Videos for members only

- **WHEN** the site marks the first candidates as given to members only
- **THEN** the reply names each with that reason, and the asking goes on with the others

### Requirement: One Video Is Tried After A Refusal

For a bounded time after a stop, a call SHALL ask for one video, and for the others only when the site gives captions for it. A video that the site gives only to some people, by its own mark, SHALL be passed over, and the next one asked. A stop at a run that holds only videos which were already withheld within the hour SHALL NOT start that time, because removed videos are withheld as well.

#### Scenario: The site still refuses

- **WHEN** a call in that time asks for one video and gets no captions, or a failure, and the video does not explain itself
- **THEN** the other videos are not asked in that call

#### Scenario: The same removed videos again

- **WHEN** each call for the same candidates meets the same withheld videos and reads the others
- **THEN** a call with other candidates asks for them as usual

### Requirement: Advice After A Refusal

When the site ended the asking, the reply SHALL advise to try again later and SHALL NOT advise the same call at once. When no video could be read, the reply SHALL follow the cause, and SHALL NOT suggest that the maker used another word.

#### Scenario: The site refuses every video

- **WHEN** the site withholds the candidates until the asking ends
- **THEN** the reply advises to try again later, and names no other word to try

#### Scenario: Reads that fail slowly

- **WHEN** the first videos fail one after another until the time of the call ends, and the agent calls again
- **THEN** the first reply gives the advice of that failure, and the second call asks for the other videos first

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

### Requirement: A Personal Search Keeps The Query Private And States Its Cost

The query SHALL go from the person's server to the site only. What the server keeps or logs (the logs, the call ledger and the diagnostics) SHALL omit its text and any hash of it; the call ledger MAY keep its length. A retry that a refusal names SHALL leave `topic` for the agent to fill. The maker SHALL be kept private in the same way. The reply SHALL say that the step cost nothing.

#### Scenario: An extractor error names the query

- **WHEN** the extractor fails with a message that contains the query
- **THEN** neither the reply's diagnostics nor the log holds the query

#### Scenario: A search reply

- **WHEN** a search succeeds on a personal server
- **THEN** the reply says that the step cost nothing

### Requirement: A Question About What People Say Starts Research

The media skill SHALL trigger on a question about what a public video maker said, and about public opinion of a product, place or topic that memory does not answer. The opening instructions SHALL hold one clause, true on every deployment, that sends such a question to memory first, then to `search_public_transcripts` where listed. It SHALL ask for no save, and SHALL leave a given link to `save_source`. A name that the person's words tie to their own life SHALL go to no site.

#### Scenario: A client that defers tool texts

- **WHEN** a person asks what owners say about a product, in a client that shows only the opening instructions and tool names
- **THEN** the agent searches memory and calls `search_public_transcripts`

#### Scenario: What a maker said, by nickname

- **WHEN** a person asks what a video maker said about a public topic, by a nickname that memory does not know
- **THEN** the agent calls `search_public_transcripts` with that nickname as the maker
- **AND** it does not ask the person for a link

#### Scenario: A shared link with a question

- **WHEN** a person shares a video link and asks what it says
- **THEN** the agent calls `save_source` with that link first, as before

#### Scenario: A name that could be somebody the person knows

- **WHEN** a person asks what somebody told them, by a name that memory does not know
- **THEN** the agent asks who that is and sends the name to no site

#### Scenario: A question that memory answers

- **WHEN** the person asks what their team said about a launch
- **THEN** the agent answers from memory and does not call `search_public_transcripts`

#### Scenario: A deployment without the tool

- **WHEN** a person asks what owners say about a product on a deployment that does not list `search_public_transcripts`
- **THEN** the agent uses its own web search or asks for a link, and says when this deployment keeps video links without their text

#### Scenario: Saving is not allowed

- **WHEN** the person has not allowed saving
- **THEN** the agent does not save a video for research

### Requirement: The Skill Holds The Research Order

The media skill SHALL tell the agent to search saved transcripts and public ones, build queries without personal details, and read around a passage before quoting it. It SHALL save a video only when the person keeps it or the work goes on. For other people's experience it SHALL save one or two videos with a small comment count, if saving is allowed. It SHALL answer from what is saved while a part is `pending`, and state how many videos and comments it read.

#### Scenario: A comments part is pending

- **WHEN** a video's comments part reads `pending` at answer time
- **THEN** the agent answers from what is saved, says that the comments are on their way, and offers to look again

#### Scenario: The answer

- **WHEN** the agent answers from videos
- **THEN** it cites each video with its title, date and a link to the minute, quotes the words, keeps commenters' reports apart from the video's claims, and states how many videos and comments it read

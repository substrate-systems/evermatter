## ADDED Requirements

### Requirement: A save may ask for all comments of one video

On a personal server, `save_source` with a link SHALL accept `options.comments` with the value `"all"`, for that video only, at the first save and for a video that is already saved. The service SHALL refuse another value, and the option together with content, files or an upload, before any read. A Cloud cell SHALL refuse the option, file nothing and name the same call without it.

#### Scenario: Another value
- **WHEN** a call asks for 5,000 comments
- **THEN** it is refused before any read, and the refusal names `"all"`

#### Scenario: The link names no video
- **WHEN** a call with the option gives the link of an article
- **THEN** the article is saved, and the reply says that no comments are read for this link

#### Scenario: A Cloud account
- **WHEN** a call with the option reaches a Cloud cell
- **THEN** nothing is filed, and the reply says that comments are not read there and names the same call without the option

### Requirement: All comments means both orders

The service SHALL read all comments in the site's order of importance and after them from the newest to the oldest. It SHALL count each comment once and keep up to 10,000. The discussion file SHALL state that it holds such a read.

#### Scenario: The first save asks for all comments
- **WHEN** a person saves a video for the first time and asks for all comments
- **THEN** the comments job makes both passes, with a limit of 10,000

#### Scenario: A video with more comments than can be kept
- **WHEN** the site states 50,000 comments and the person asks for all
- **THEN** the page holds the comments that the site ranks highest and after them the newest, 10,000 in all, and the reply gives both counts

### Requirement: An explicit request reads the site again

A call that asks for all comments of a saved video SHALL read the site again and SHALL take the site's count from that read. Only a read of all comments from the last hour SHALL answer it instead, and the reply SHALL then give the time of that read.

#### Scenario: The discussion came after the save
- **WHEN** a video was saved with 400 comments, the site now has 5,000 and the person asks for all comments
- **THEN** the site is read again, and the new page states the count of today

#### Scenario: The same request twice
- **WHEN** a call asks for all comments ten minutes after such a read ended
- **THEN** the saved discussion answers it, and the reply gives its time

### Requirement: A new read keeps what was saved

The new read SHALL be filed as a discussion page of its own. The Source's `discussion` SHALL name the new page first and keep every link that it held. The earlier page SHALL NOT change. An edit of the pointer during the job SHALL be kept. A read that fails, or that brings fewer than half of the comments of the page that stands first, SHALL file nothing, and the reply SHALL say what the site gave.

#### Scenario: More comments come
- **WHEN** a saved video has a discussion and a read of all comments brings more
- **THEN** a new discussion page is filed and the Source names it first
- **AND** the earlier page is unchanged and is still named

#### Scenario: The site ends its lists early
- **WHEN** the saved page holds 1,000 comments and the new read brings 40
- **THEN** no page is filed, the saved page stays first, and the reply says that the site gave 40 this time

#### Scenario: The new read fails
- **WHEN** the site refuses one of the two passes or the read reaches its time limit
- **THEN** the saved discussion can be read as before, and the reply gives the reason and the next call

### Requirement: A request that meets an open job is answered plainly

A request SHALL turn an open comments job that has not started its read into a read of all comments. When a plain read has started, the call SHALL wait for it for a bounded time. When it ends in that time, the call SHALL open the read of all comments. Otherwise the reply SHALL say that a smaller read is running and that the same call asks again. When a read of all comments is running, the call SHALL open nothing and SHALL report that read.

#### Scenario: The smaller read is still running
- **WHEN** a plain read is running, a call asks for all comments and the read does not end while the call waits
- **THEN** the reply says that a smaller read is running and names the call to send again

#### Scenario: The same call while its read runs
- **WHEN** a read of all comments is running and the same call arrives again
- **THEN** the reply reports that read as `pending`, and no second read starts

### Requirement: A reply tells a new read apart from what is there

While a saved discussion can be read, `comments` SHALL stay `present`. The state of a new read SHALL be given beside it. When the page that stands first comes from a plain read and the site stated more comments than it keeps, the reply SHALL name the call that asks for all comments. After a read of all comments it SHALL NOT offer a larger one. The other discussion pages SHALL be listed with their dates and counts. A caller from whom something could be withheld SHALL get none of these.

#### Scenario: A new read is running
- **WHEN** a discussion is saved and a read of all comments runs
- **THEN** `comments` is `present` with the saved page, and the new read is `pending`

#### Scenario: The site's list ended before its count
- **WHEN** a plain read reached the end of the site's list with 800 comments and the site states 5,000
- **THEN** the reply gives both counts and names the call that asks for all comments

#### Scenario: Twenty jobs are open
- **WHEN** a call asks for all comments of a saved video while the vault has 20 comments jobs open
- **THEN** `comments` stays `present` with the saved page, and the reply says why no new read started

### Requirement: The agent weighs what viewers say

The shipped media skill SHALL tell the agent to say where viewers agree, where they dispute the video and what they add, apart from what the video claims, and how many comments it read. It SHALL tell the agent to ask for all comments only when the person wants them or the question needs them.

#### Scenario: A person asks what viewers think
- **WHEN** a person asks what viewers think of a saved video
- **THEN** the agent names agreement, dispute and additions apart from the video's own claims, and says how many comments it read

## MODIFIED Requirements

### Requirement: A link alone asks the service to fetch it

`save_source` SHALL fetch the link when the call has `url`, `content` is absent or blank, `files` is absent or empty, and `options` is absent or empty; `null` counts as absent. On a personal server it SHALL also fetch the link when `options` holds `comments` alone. The call MAY carry the top-level `title`, `source_kind`, `domain`, `projects`, `tags`, `why` and `sensitivity`. `source_kind` SHALL be optional, and the route's default kind SHALL apply. A call with `url`, no `content` and any other `options` SHALL keep today's behaviour.

#### Scenario: An agent saves an article by its link
- **WHEN** an agent calls `save_source(title, url)` for a public article
- **THEN** the service fetches the page and stores its HTML as the original and its main text as the supplied text
- **AND** the reply has the outcome `saved`, the Source ref and `text: ready`

#### Scenario: A link with options keeps today's behaviour
- **WHEN** an agent calls `save_source` with `url`, no `content` and `options` that hold anything but `comments`
- **THEN** the service answers as it did before this change and fetches nothing

#### Scenario: An address longer than 2048 characters
- **WHEN** an agent calls `save_source(title, url)` with a `url` of 2049 characters
- **THEN** the service refuses with "shorten the address (remove tracking parameters) or save the text with content" and fetches nothing

#### Scenario: An empty files list
- **WHEN** an agent calls `save_source(title, url, files=[])`
- **THEN** the service treats the call as a fetch request

### Requirement: A comments job repeats no finished step

The job SHALL keep the comments it read until it has filed them. A restart SHALL continue from the last completed step. One address SHALL have at most one open comments job. A repeat save SHALL reuse a readable discussion, unless the call asks for all comments. It SHALL attach a replacement for a missing or damaged dataset it filed using the Source revision it checked. It SHALL preserve a newer owner edit.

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

### Requirement: A discussion states how much it holds

The job SHALL keep at most 10,000 comments when the call asked for all, or else the owner's comment limit, or 1,000 when the owner set none. It SHALL keep at most five replies in each thread. The discussion file SHALL state both limits, the number kept, the count that the site stated at that read, and whether it was a read of all comments. It SHALL NOT present the number read as the site's count.

#### Scenario: A video with more comments than the limit
- **WHEN** the site states 5,000 comments and the limit is 1,000
- **THEN** the discussion file holds at most 1,000 comments and states 5,000
- **AND** the `comments` part gives both counts

### Requirement: A part's state outlives its record and respects access

A stored part SHALL stay `present` after the record of its job expires. The owner's reply SHALL take the counts of a discussion, and the time of the read that they come from, from the discussion file. A caller who may not read a part SHALL see it as `not_fetched`.

#### Scenario: A caller who may not read the discussion
- **WHEN** a Source's discussion page is withheld from the caller
- **THEN** `comments` reads `not_fetched`, and a save by that caller files no second discussion page

#### Scenario: An old record
- **WHEN** the job record of a save has expired and the Source has a discussion page
- **THEN** `sources.by_url` lists `comments` as `present`, with the number kept, the number that the site stated and the time of that read
- **AND** when the site stated more comments than the page keeps and the page comes from a plain read, the reply names the call that asks for all comments

#### Scenario: A discussion file without counts
- **WHEN** the discussion page that stands first names no number of comments
- **THEN** `comments` is `present` and says that the counts are in the discussion file

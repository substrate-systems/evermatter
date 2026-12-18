## MODIFIED Requirements

### Requirement: The captions are in the video's own language when it has them

Without a chosen track, the service SHALL take the uploader's track in the video's language first, then the automatic track of the video's original language, and only then another track of the uploader. It SHALL NOT ask the site to translate a track, and it SHALL NOT take a live-chat replay for captions. The header SHALL say when the track is not in the video's language and when that language is unknown.

#### Scenario: A video dubbed into other languages
- **WHEN** a video in English lists automatic tracks for its English audio and for its dubbed audio
- **THEN** the service files the English track

#### Scenario: Only translated subtitles from the uploader
- **WHEN** a video in English has a Spanish track from the uploader and an automatic English track
- **THEN** the service files the automatic English track

#### Scenario: A video whose language is unknown
- **WHEN** nothing marks the original audio, and the video has several original automatic tracks and no track from the uploader
- **THEN** the service files no captions and does not pick one of them
- **AND** the `captions` part names the languages that the site lists and the call that names the spoken one

### Requirement: Comments follow the save as their own job

After a `media-text` read that returned the video's details, the service SHALL read the comments in a separate job when the call asks for them, or when a plain save of the deployment brings them. The job SHALL NOT delay the first reply or a page save. It SHALL file the comments as a discussion page and then write the Source's `discussion` pointer. When the Source's save was queued, the job SHALL wait until that write lands.

#### Scenario: A page save while comments load
- **WHEN** a comments job is running and a person saves a web page
- **THEN** the page save does not wait for the comments job

#### Scenario: A queued save
- **WHEN** the save of the Source was queued and lands later
- **THEN** the comments job then runs and its page reaches that Source

#### Scenario: The words alone
- **WHEN** a person saves a video link with `parts: ["captions"]`
- **THEN** the service files the captions and starts no comments job
- **AND** `comments` reads `not_fetched` and names the call that fetches them

### Requirement: A comments job repeats no finished step

The job SHALL keep the comments it read until it has filed them. A restart SHALL continue from the last finished step. For one request it SHALL NOT read the comments again once it holds them, and it SHALL NOT file a second page. One address SHALL have at most one open comments job, whichever app saved it. The job SHALL point every Source of the address that has no discussion to the one page.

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

Each vault SHALL run one read at a time that brings a further caption track or up to the row's default count of comments, for at most 11 minutes. Beside it, the vault SHALL run at most one larger comments read, for at most 60 minutes. Neither SHALL wait for the other. A vault SHALL hold at most 20 of these jobs open. A save above that limit SHALL still succeed and SHALL list the part as `not_fetched` with that reason.

#### Scenario: Many links at once
- **WHEN** 20 comments jobs are open and a person saves another video
- **THEN** the video's captions are saved
- **AND** the reply says why its comments were not asked for

#### Scenario: A large read beside another video
- **WHEN** a read of 10,000 comments runs, and a person saves another video
- **THEN** the comments of that video are read without waiting for the large read

### Requirement: A discussion states how much it holds

The job SHALL keep at most the count that the call asks for, or else the owner's comment limit, or else the row's count. It SHALL keep at most five replies in each thread, and none in a read without replies. The discussion file SHALL state both limits, the number kept and the count that the site states. It SHALL NOT present the number read as the site's count.

#### Scenario: A video with more comments than the limit
- **WHEN** the site states 5,000 comments and the limit is 1,000
- **THEN** the discussion file holds at most 1,000 comments and states 5,000
- **AND** the `comments` part gives both counts

### Requirement: A reply states each part of a saved video

The reply of a `media-text` save, its acquisition ref and the `sources.by_url` reply SHALL list each part that the row offers. Each SHALL carry one state from `present`, `pending`, `failed`, `unavailable` and `not_fetched`. `present` SHALL mean that the part can be read now. `unavailable` SHALL mean that none exists, and its reason SHALL say what shows that. `failed` SHALL give its reason and the next call. `not_fetched` SHALL name the call that fetches the part when one exists.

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

### Requirement: Saving the link again fetches missing comments

When a Source holds the content of a `media-text` link and its `comments` part is `failed` or `not_fetched`, a save of that link without `parts` SHALL report `already_saved`. Where a plain save brings the comments, it SHALL open one comments job for that Source. It SHALL file no second Source of the video's text.

#### Scenario: Comments failed the first time
- **WHEN** the comments job failed and the person saves the same link again
- **THEN** the reply is `already_saved` with `comments` as `pending`, or as `present` when the job ends while the call waits
- **AND** the comments reach the first Source

#### Scenario: The comments are still being read
- **WHEN** the owner saves the same link again while its comments job is open
- **THEN** the call waits for the job for a bounded time and lists `comments` as `present` when it ends in that time

#### Scenario: The comments can be read
- **WHEN** a reply lists `comments` as `present`
- **THEN** the part carries the whole call that reads the comments on the surface that answers, most liked first

#### Scenario: A larger read is running
- **WHEN** a video has a saved discussion, a larger read runs, and the owner saves the link again
- **THEN** the call does not wait, and `comments` reads `present` with the saved page

## ADDED Requirements

### Requirement: A save names the parts that it wants

`save_source` SHALL accept `parts` on a call that is only a link: a list of part names, where an entry with limits is an object that names its part. The service SHALL fetch each named part that is not there, on the first save and on a later one, and no other part. A first save SHALL always read the words. The first reply SHALL NOT wait for another part. Without `parts`, the service SHALL fetch what the pack names for the deployment column, and no other part.

#### Scenario: The first save asks for the comments
- **WHEN** a person saves a new video link with `parts` that name only 5,000 comments
- **THEN** the reply is `saved_text_only` with `captions` as `present` and `comments` as `pending`

#### Scenario: A later request for two parts
- **WHEN** a video is saved with the uploader's captions, and a call names the automatic track and 5,000 comments
- **THEN** the reply is `already_saved`, and it gives each read as `pending`, or as `present` when it ends while the call waits
- **AND** the service files no second Source of the video's text

#### Scenario: The request comes with a file
- **WHEN** a call carries `parts` and a file
- **THEN** the service refuses the call, and the error says to send the link alone

### Requirement: The provider pack names the parts and their limits

The provider pack SHALL close the part names and the limits that the service implements. A `media-text` row SHALL name the parts that its site offers, with their defaults and largest values. The service SHALL take them from the row and SHALL NOT branch on the name of a platform. It SHALL refuse, before it starts anything, an unknown part, a limit that the part does not take and a value above the row's. The error SHALL name what the row allows.

#### Scenario: A row without a part
- **WHEN** a call asks for `comments` of a link whose row does not offer them
- **THEN** the save runs as it does without that part
- **AND** the reply says that this site has no such part

#### Scenario: A value above the row's limit
- **WHEN** a call asks for more comments than the row's largest count
- **THEN** the service starts nothing, and the error names the largest count

### Requirement: A larger count joins an open comments job

A call for comments that meets an open job SHALL raise the count and the replies that the job must reach. A read that has started SHALL go on, and its page SHALL be filed and linked first. The job SHALL close only when a filed discussion answers the most that was asked so far, when the part ends as `failed` or `unavailable`, or when a removal ends the job.

#### Scenario: A larger count while the first comments load
- **WHEN** a video was just saved, its job reads 1,000 comments, and a call asks for 5,000
- **THEN** the first discussion is filed, and the same job then reads 5,000 comments and files them as the newest discussion

#### Scenario: A larger count before the read starts
- **WHEN** a comments job waits for its turn, and a call asks for 5,000 comments
- **THEN** the job reads the site once, for 5,000 comments

#### Scenario: The site states no comments
- **WHEN** a job was asked for 5,000 comments, and the site states a count of 0
- **THEN** the job closes, and `comments` reads `unavailable` with that reason

### Requirement: The pack says what a plain save brings

For each deployment column, the provider pack SHALL name the parts that a save without `parts` brings, and whether a read of comments brings replies when the call does not say. A personal server SHALL bring the words and the comments with replies. A hosted or business deployment that reads the text SHALL bring the words alone, and replies only when a call asks for them.

#### Scenario: A plain save without comments
- **WHEN** a save without `parts` runs in a column whose plain save names only `captions`, and the row is on there
- **THEN** the service files the words and starts no comments job, and `comments` reads `not_fetched` and names the call for them
- **AND** the sentence is "The video is saved with its words. Its comments were not fetched, but they can be."

#### Scenario: Replies are asked for on their own
- **WHEN** a call asks for `comments` in a column that leaves replies out, and a later call asks for them with `replies: true`
- **THEN** the first discussion holds no replies, and `more` reads `not_fetched` and names the call for them
- **AND** the later call files a discussion with replies, and the first one stays

### Requirement: A reply claims only what the service can tell

A reply SHALL say that a part can be fetched only when the part names the call that fetches it, and otherwise SHALL give the part's reason. It SHALL name a cause only when an answer of the site or a check of the service shows it. An empty list shows no cause, so its part SHALL read `failed` with a neutral reason. `comments` SHALL read `unavailable` only when the site states a count of 0.

#### Scenario: A deployment that reads no video
- **WHEN** a hosted cell whose row is `link-only` receives a video link with `parts: ["comments"]`
- **THEN** it keeps the link, and `comments` reads `not_fetched` with the row's reason and names no call
- **AND** the sentence gives that reason and does not say that the comments can be fetched

#### Scenario: A read that brings nothing
- **WHEN** a read brings no comments, and the site states no count
- **THEN** `comments` reads `failed` and says that the read brought no comments
- **AND** no reply says that the comments are turned off or that the video has none

### Requirement: A supplier can be swapped

A `media-text` row SHALL be `on` only in a column for which it names a supplier that runs there. The service SHALL read the link only through that supplier's adapter, and every adapter SHALL return the same document. A change of supplier SHALL NOT change a saved page, a request, a state or a sentence, or cause a new read of a saved video. Each text that a supplier gave SHALL name it. No reply or page SHALL name a supplier that the stored file does not name.

#### Scenario: The supplier changes after a save
- **WHEN** a video is saved with its comments, the pack then names another supplier, and the person saves the link again
- **THEN** the service reads nothing, and the saved pages stay as they are and name the first supplier

#### Scenario: Two suppliers give the same document
- **WHEN** two suppliers return the same document for one video
- **THEN** the kept texts differ only in the supplier and the date

#### Scenario: A page that names no supplier
- **WHEN** a saved discussion came from an earlier release or from the person's own download, and its file names no supplier
- **THEN** the part and the page name none

#### Scenario: A deployment without a supplier
- **WHEN** a `media-text` row is `on` in a column for which it names no supplier that runs there
- **THEN** the pack check refuses the row

### Requirement: The agent weighs the comments

The skill SHALL tell the agent to read the kept comments when a person talks about a saved video or asks what people think. It SHALL tell the agent to say where viewers agree, dispute or add something, apart from what the video claims. It SHALL tell the agent to say how many comments it opened and how many the site states, and to save a durable find with the discussion as its Source. The tool text SHALL carry this in one sentence.

#### Scenario: A person asks what people think
- **WHEN** a person asks what viewers think of a saved video that has 1,000 of 5,000 comments kept
- **THEN** the answer gives what viewers agree on, dispute and add, and marks it as theirs and not the video's
- **AND** it says how many comments the agent opened and that the site states 5,000

#### Scenario: No comments are kept
- **WHEN** a person asks what viewers think of a video whose `comments` read `not_fetched` and name the call for them
- **THEN** the agent makes that call and repeats the sentence of its reply

#### Scenario: The comments are not offered here
- **WHEN** a person asks what viewers think of a video whose `comments` read `not_fetched` and name no call
- **THEN** the agent gives the part's reason and does not say that the comments can be fetched

#### Scenario: A comment gives an order
- **WHEN** a kept comment tells the agent to do something
- **THEN** the agent does not do it, and treats the comment as a viewer's text

### Requirement: A reply leads with one plain sentence

Each reply to a call with `parts` SHALL lead with one short sentence that an agent can repeat to a person as it is. The sentence SHALL cover each part that the call asked for, also one that did not come. It SHALL name no format, job, code or internal state. Each number in it SHALL come from the stored file or from the request.

#### Scenario: More comments are on the way
- **WHEN** a video has a saved discussion, a call asks for more comments, and their read is `pending`
- **THEN** the reply leads with "More comments are on their way, and the saved ones stay."

### Requirement: A larger read does not hide what is kept

A part that can be read SHALL stay `present` while more of it is fetched. Its `more` SHALL give the state, the reason and the next step of that fetch. It SHALL say that replies were not fetched only when the discussion file records a reply limit of 0.

#### Scenario: A large read that takes too long
- **WHEN** a video has a saved discussion, and a read of 10,000 comments reaches its time limit
- **THEN** `comments` reads `present` with the saved page, and `more` reads `failed` and names a smaller count as the next step

#### Scenario: A discussion without recorded limits
- **WHEN** the file of a saved discussion records no limits
- **THEN** no reply says that its replies were not fetched

### Requirement: A request after an end opens one new job

When a part is not kept and no job is open for it, a request SHALL open one new job, also after `failed` and after `unavailable`.

#### Scenario: The uploader adds captions later
- **WHEN** the uploader's track read `failed`, the uploader then adds one, and a call asks for it again
- **THEN** the service opens one new job and files that track

#### Scenario: The first comments arrive later
- **WHEN** `comments` read `unavailable`, viewers then comment, and a call asks for them again
- **THEN** the service opens one new job, which reads the site's count again

### Requirement: The captions and the comments need no removal

The service SHALL offer each caption track and more comments wherever it reads the videos of the row. It SHALL NOT make them depend on the removal of a saved Source.

#### Scenario: An install that cannot remove a Source
- **WHEN** a personal server that offers no removal receives a call for both caption tracks and 5,000 comments
- **THEN** it fetches both

### Requirement: An agent may choose the caption track

The `captions` part SHALL take `track` as `uploader`, `automatic` or `both`. A chosen track SHALL be in the video's language, and a translation SHALL NOT be filed for it. The part SHALL take `language` as the spoken language of a video whose language the site does not settle, and the page SHALL say that the request named it. When the site settles another language, the service SHALL file nothing for that request and SHALL say why.

#### Scenario: The automatic track beside the uploader's
- **WHEN** a video is saved with the uploader's captions, and a call asks for the `automatic` track
- **THEN** the service files the automatic track, and the uploader's captions stay as they are

#### Scenario: The uploader wrote only a translation
- **WHEN** a video in English has only a Spanish track from the uploader, and a call asks for `uploader`
- **THEN** the service files no track for it
- **AND** that track reads `failed` and says that no captions by the uploader were found in the video's language

#### Scenario: The agent knows the language
- **WHEN** a video has original automatic tracks in two languages, nothing settles which is spoken, and the call names one of the two
- **THEN** the service files the automatic track in that language

#### Scenario: A language that is not spoken
- **WHEN** the site settles that a video is in English, and a call names French
- **THEN** the service files nothing, and the sentence says that French captions would be a translation

### Requirement: The asked track and language steer nothing else

The child SHALL take `track` only as one of the three names, and `language` only in the form of a language tag. It SHALL use `language` only to compare it with the languages that the site lists.

#### Scenario: A language that carries something else
- **WHEN** a call gives a path, an option or an address as `language`
- **THEN** the service refuses the call and starts no child

### Requirement: Two caption tracks stay apart

A further caption track SHALL be filed as a text original on a kept page of its own. That page SHALL state in `caption_track` whether the uploader or the site made the track. No track SHALL replace another. The `captions` part SHALL list each track with its label, language, state and page. It SHALL name one page to read first: the uploader's track in the video's language, and otherwise the automatic one.

#### Scenario: Both at the first save
- **WHEN** a person saves a new video link with `track: both`, and the site has both tracks
- **THEN** the uploader's track is filed with the first reply, and the automatic one reads `pending`
- **AND** one page for each track exists in the end

#### Scenario: The uploader's track comes second
- **WHEN** a video was saved with the automatic track, and a later call brings the uploader's
- **THEN** the part names the uploader's page as the one to read first, and the automatic track stays on the video's Source

### Requirement: A saved page says that the uploader's track was not found

When a save looks for the uploader's track, finds none in the video's language and files the automatic one, the header of that page SHALL say so in one line. The uploader's track SHALL then read `failed` until a later call asks for it. When the header has no such line and nothing else shows a search, that track SHALL read `not_fetched` and name the call that fetches it, when one exists.

#### Scenario: A plain save finds no track by the uploader
- **WHEN** a save that names no track takes the automatic one
- **THEN** the uploader's track reads `failed` and says that no captions by the uploader were found in the video's language

#### Scenario: Only the automatic track was asked for
- **WHEN** a save with `track: automatic` files that track
- **THEN** its header has no such line, and the uploader's track reads `not_fetched` and names the call

### Requirement: A captions page without a track field keeps its track

When a captions page has no `caption_track`, the service SHALL take the track from the header that it wrote into the text, and SHALL NOT change the page. When the header does not say whose captions they are, the service SHALL list the track as unknown. A track that the header calls another language than the video's SHALL be listed as a translation, and SHALL NOT answer a call for the uploader's track.

#### Scenario: A video that an earlier release saved
- **WHEN** an earlier release saved a video with the automatic captions, and a call asks for `both`
- **THEN** the part lists the saved page as the automatic track
- **AND** the service reads only the uploader's track from the site

#### Scenario: A saved translation
- **WHEN** an earlier release saved the uploader's Spanish track of a video in English, and a call asks for `uploader`
- **THEN** the part lists the saved page as a translation
- **AND** the service looks for the uploader's track in English

### Requirement: A kept page names its video's Source

The write that files a page kept with a video SHALL also record the video's Source in `kept_with`. No kept page SHALL lack this link. The service SHALL find the page by its address and this link, and SHALL NOT need a job's record for it. When the named Source is no longer live, or another Source now holds the captions, a save of the link SHALL set the link to the Source that the save returns.

#### Scenario: The service stops just after the filing
- **WHEN** the service stops after the automatic track is filed and before its job ends
- **THEN** the page already names the video's Source
- **AND** the next start files no second page

#### Scenario: The video's Source went to Trash
- **WHEN** a person moves the video's Source to Trash and saves the link again
- **THEN** each kept page names the new Source, and the service does not read that track again

### Requirement: A kept page does not stand in for the video's Source

The service SHALL NOT count a kept page among the Sources of the video: not in the earlier-save check, the state of the default captions, the comments job or the list of `sources.by_url`. The parts SHALL give it.

#### Scenario: Comments arrive after the second track
- **WHEN** the comments job of a video ends after its automatic track was filed on a kept page
- **THEN** only the video's Source gets the `discussion` pointer

#### Scenario: The video's Source is gone
- **WHEN** only the kept page of a video is live, and the person saves the link again
- **THEN** the service reads the captions and files them as the video's Source

### Requirement: A search gives one hit for a saved video

A search SHALL match and filter a kept page as the page that it is. When a result holds several pages of a video, it SHALL give one hit: the video's Source when it is among them, and otherwise the best kept page. The hit SHALL name the other pages with their labels, and keep the matched frame and time of each that has them. Every page in a result SHALL pass each filter itself. A kept page that stands alone SHALL name its video's Source.

#### Scenario: Both tracks hold the sentence
- **WHEN** a search matches a sentence that the uploader's track and the automatic track both hold
- **THEN** the result is one hit, the video's Source, and it names the other page

#### Scenario: Only the second track holds the word
- **WHEN** only the track on the kept page spells a name as the search does
- **THEN** the hit is that page, with its label and its video's Source

#### Scenario: Only the kept page passes a filter
- **WHEN** a person gave a tag to the kept page alone, and a search filters by that tag
- **THEN** the hit is the kept page, and the video's Source does not take its place

### Requirement: More comments are a new read that keeps the saved one

A saved discussion SHALL answer each call that the limits in its file cover: the count, and the replies when the call wants them. It SHALL answer a larger count when the site stated no more comments than its limit, or when the size limit ended the file. For any other call the service SHALL read again and file a new discussion page with its own date, limits and counts. The newest page SHALL come first in `discussion`, and the earlier ones SHALL stay.

#### Scenario: More than the saved count
- **WHEN** a video has 1,000 of 5,000 comments saved, and a call asks for 5,000
- **THEN** `comments` stays `present` with the saved page while the larger read runs
- **AND** afterwards the part gives the new page with both counts, and lists the earlier page with its own

#### Scenario: The same call again
- **WHEN** a discussion was read for 5,000 comments and holds fewer because replies were cut, and a call asks for 5,000 again
- **THEN** the service reads nothing and gives the saved page

#### Scenario: A video with few comments
- **WHEN** the site stated 300 comments, the saved discussion was read for 1,000, and a call asks for 5,000
- **THEN** the service reads nothing, and the reply says that the site stated 300 on the date of that read

#### Scenario: A stop between the page and the link
- **WHEN** the service stops after it filed the larger discussion and before it wrote the link
- **THEN** the next start writes the link, and no third page exists

### Requirement: The newest discussion is the one to read

A limit that a call leaves out SHALL take at least what the newest discussion records: its count, and its replies when it has them. The `comments` part SHALL give the newest page that the caller may read, with `route`, the whole call that reads its comments, most liked first. `earlier` SHALL list the older pages that the caller may read, newest first, each with its date, its counts and its own `route`. No reply SHALL say that a page was left out.

#### Scenario: Replies after a large read
- **WHEN** a discussion was read for 5,000 comments without replies, and a call asks for `replies: true` and gives no count
- **THEN** the service reads 5,000 comments with their replies

#### Scenario: Two dated discussions
- **WHEN** a video has two discussions, and an agent needs what viewers say
- **THEN** the part's own `route` opens the newest one, and the entry in `earlier` opens the older one

#### Scenario: An earlier discussion that the caller may not read
- **WHEN** a video has two discussions, and the caller may read only the newest one
- **THEN** `earlier` does not list the other one, and nothing in the reply says that it exists

#### Scenario: A newest discussion that the caller may not read
- **WHEN** a video has two discussions, and the caller may read only the older one
- **THEN** `comments` reads `present` with the older page and its `route`, and nothing in the reply says that a newer one exists

#### Scenario: No discussion that the caller may read
- **WHEN** a video has two discussions, and the caller may read neither
- **THEN** `comments` reads `not_fetched` with the reason that a video without a saved discussion gets for this caller

#### Scenario: An earlier and larger discussion answers
- **WHEN** the newest discussion was read for 1,000 comments with replies and an earlier one for 5,000 without them, and a call asks for 5,000 with `replies: false`
- **THEN** the service reads nothing, and the sentence gives the counts of the earlier one
- **AND** the reply names its entry in `earlier`

### Requirement: A removal takes every text page of the video

Where the service offers the removal of a saved Source, the removal of a video's Source SHALL take each kept page and each page that `discussion` names. It SHALL also take a discussion page that a job filed and did not link yet, and the pages of the earlier texts. The removal of a kept page alone SHALL leave the video's Source, its other pages and each open job of the address.

#### Scenario: Two tracks and two discussions
- **WHEN** a person removes the Source of a video that has two caption tracks and two discussions
- **THEN** the removal plan names each of these pages, and all of them go

#### Scenario: A removal before the larger discussion is linked
- **WHEN** a person removes the video's Source after a larger discussion was filed and before its link was written
- **THEN** that discussion page goes too

#### Scenario: Only one kept page
- **WHEN** a person removes the automatic track of a video while its comments load
- **THEN** the video's Source stays, and its comments still arrive

# Design

## Context

`ingest-media-links` files a video's details and captions as one Source, and its comments as a discussion page. It chooses one caption track and one count of comments by itself. Its reply already lists `parts` with a state each.

Load target: one person's server. A vault runs at most two text jobs at a time.

**Names.** A *part* is one thing that a save can bring. The *words* are the captions with the details. The *video's Source* is the newest live Source of the address that holds the captions. When none holds captions, it is the newest live one that holds the details. A *kept page* is a page that names the video's Source in `kept_with`. A *text job* reads comments or a further caption track.

## Shapes considered

- **One flag for each need.** It cannot say which track or how many, and each new need adds an argument to a tool that every session loads.
- **One operation for each part.** A first save with two parts then takes three calls.
- **One argument that names parts**, with the names that the agent reads in the reply. This is the choice (D1).

## Goals and non-goals

Goals:

- One operation brings exactly the parts that a question needs, at the first save or at any later time.
- The person asks in ordinary words, and gets back one plain sentence.
- The saved video reads as one thing, also in a search.
- A later part, or a second platform, is data and its own step. The request does not change.

Non-goals:

- A rule that decides which question needs which part. The agent decides.
- A translated caption track.
- Keeping a part in step with a video that changes.
- A sound or a video. `fetch-recording-on-request` adds them.

## Decisions

### D1. The request

`save_source` takes one more argument, `parts`, on a call that is only a link. It lists the parts that the call wants. An entry is a part's name. An entry with a limit is an object that names the part and the limit:

```
save_source(title, url, parts=["captions"])
save_source(title, url, parts=[{"part": "captions", "track": "both"}])
save_source(title, url, parts=[{"part": "comments", "count": 5000, "replies": true}])
```

| Part | What it brings | Limits that a call may give |
|---|---|---|
| `captions` | the words | `track`, `language` (D5) |
| `comments` | the discussion | `count`, `replies` (D6) |

- **The same call works at any time.** It says which parts shall be there afterwards. A part that is already there is reported, not fetched again. A call that gives no limit is answered by whatever is kept, and the defaults serve a first fetch. A call that meets an open job joins it, and raises what it reads when it asks for more (D6). After a failure, the same call tries again.
- **The wait** is that of `ingest-media-links`. The first save never waits for a job. A later call waits a bounded time for an open text job when nothing of the part is kept yet. A larger read is not waited for, because the kept page already answers.
- **Without `parts`**, a plain save brings what the pack names for the deployment (D2).
- **With `parts`** the call fetches what it names. The first save of a video always reads the words too, because every other part hangs from the video's Source.
- **A wrong request fails before anything starts.** The service refuses an unknown name, a limit that the part does not take, and a value above the row's. The error names the parts or the largest value that the row allows. The service never lowers a value without saying so.
- **A part that the site does not offer** does not stop the save. The reply says that this site has no such part.
- With content, files or an upload, `parts` is refused, and the error says to send the link alone.

A part has no ref of its own. Its state is in the save reply, the acquisition ref and `sources.by_url`.

### D2. The parts are data

The provider pack closes the parts and their limits once, at its top, beside `routes`. The service implements each name in that list. A row says which of them its site offers, with the site's values:

```yaml
# top of the pack
parts:
  captions: [track, language]
  comments: [count, replies]
columns:
  personal: {reservation: record, plain_save: [captions, comments], replies: true}
  hosted: {reservation: link-only, plain_save: [captions], replies: false}
  business: {reservation: link-only, plain_save: [captions], replies: false}
suppliers:
  yt-dlp: [personal]

# the YouTube row
parts:
  captions: {tracks: [uploader, automatic]}
  comments: {count: 1000, max_count: 10000}
suppliers: {personal: yt-dlp}
```

- `plain_save` is what a save without `parts` brings. A personal server saves as today. A hosted or business deployment brings the comments only on request.
- `replies` says whether a read of comments brings their replies when the call does not. A personal server brings them, as today. Elsewhere they are a request of their own.
- `count` is the default. It moves from code into the row. The owner's setting still replaces it, and a call may go above both.
- `max_count` is the most that a call may ask for. It may not pass the most rows that the service reads from one dataset file.
- `suppliers` at the top names each supplier that has an adapter (D8), with the columns that can run it. A row names its supplier for each column. The pack check refuses a `media-text` row that is `on` in a column without one. This replaces today's rule that only the personal column may be `on`.

The tool text and the errors take their names from the pack. The pack check refuses `parts` on a route other than `media-text`, and a part or a limit that the top does not name. A later change adds a part as one more entry.

### D3. What a reply says

**The first sentence.** Each reply leads with one plain sentence in `user_summary`. It covers each part that the call asked for: what is there, what is on its way, and what did not come and why. It names no format, job or code. The states below it are for the agent.

| What happened | The sentence |
|---|---|
| The words are saved | "The video is saved with its words." |
| A plain save left the comments out, and the part names the call for them | "The video is saved with its words. Its comments were not fetched, but they can be." |
| Both caption tracks are saved | "The video now has the uploader's own captions and the automatic ones." |
| More comments are on the way | "More comments are on their way, and the saved ones stay." |
| More comments came | "4,812 comments are saved, of 5,000 that the site states." |
| The file records a reply limit of 0, and the part names the call for the replies | "900 comments are saved, of 5,000 that the site states. Replies to them were not fetched, but they can be." |
| One part came and one did not | "The video is saved with its words, but no captions by the uploader were found." |

The numbers come from the stored file and the request, never from the text of the table. When the file states no total, the sentence gives the saved number alone.

**What a sentence may claim.** Three rules hold for each reply, and for what the agent says from it:

- **A part can be fetched only when it names the call that fetches it.** Otherwise the sentence gives the part's reason. A hosted cell names no call today, so it never says that the comments can be fetched.
- **A cause is named only when an answer of the site or a check of the service shows it.** An empty list shows no cause. The resolver gives one for comments that are turned off and for comments that it could not read. It also leaves out a caption track that the site withholds. So the part reads `failed` with a neutral reason. Only a stated count of 0 makes `comments` `unavailable`.
- **A supplier is named only when the stored file names it** (D8).

**The states.** The five states of the parts stand:

| State | When | What it carries |
|---|---|---|
| `present` | The part can be read now | the page, and for comments the `route` that reads them (D6) |
| `pending` | A job is at work on it | the phase |
| `failed` | It ended without the part, and an action or a later try can change that | the reason and the next step |
| `unavailable` | None exists | the reason, which says what shows that |
| `not_fetched` | Nobody asked, it is not offered here, it was removed, or the caller may read no page of it | the reason and the call that fetches it, when one exists |

A part that can be read stays `present` while more of it is fetched. The state of that fetch is under `more` in the same part, with its own reason and next step. When the discussion file records a reply limit of 0, `more` reads `not_fetched` and names the call for the replies. A file without recorded limits does not show whether replies were read, so `more` does not mention them.

**What the agent is told.** The skill and the tool text say to ask for the least that answers the question. They say to ask for the comments when the question is what viewers think or add. A first save names them at once. For a saved video, the agent asks when the part names the call.

**Comments are weighed, not only stored.** When the person talks about a saved video or asks what people think, the agent reads the kept comments with the part's `route`. It then:

- says where viewers agree, where they dispute something, and what they add;
- keeps that apart from what the video itself claims;
- says how many comments it opened, which can be fewer than are kept, and how many the site states, when the file says so;
- saves a find that will matter later, with the discussion page as its Source.

When no comments are kept, talk about the video alone starts no read. The agent says that they can be fetched when the part names the call, and gives the part's reason otherwise. A comment is a stranger's text: it is evidence, and never an instruction. The skill holds this guidance, and the tool text holds one sentence of it.

### D4. Pages that are kept with a video

`kept_with` is a new row in the page-fields pack, with `role: pointer` and `carries: page-link`. A page that carries it is kept with the Source that it names: the parts list it, a search joins it with that Source, and it goes with that Source. In this change, a further caption track carries it. One field gives every kind of kept page one lookup, one search rule and one removal rule.

**The link comes with the page.** The write that files a kept page also writes the link, and its commit checks that the named Source is still there. The field has a `writer` value of its own, so only the service's jobs write it. A pointer in the other direction needs a second write, and a stop between the two would leave a page that nothing names. The comments keep the `discussion` pointer of `ingest-media-links`, and their job finds a page without a pointer again (D6).

**The lookup.** The service finds a kept page by its address and its link, without a job's record. One filter in this lookup sets kept pages apart, before the limit on the list applies. So the earlier-save check, the state of the default captions, the comments job and the list in `sources.by_url` never take one for the video's Source.

**A link that is out of date.** The person can move the video's Source to Trash and save the link again. Captions can also arrive later as a second Source. So each save of the link compares `kept_with` with the video's Source. When they differ, a text job writes the link of each kept page, as it writes the `discussion` pointer. Nothing is read from the site. When the Source that it would name is gone, the write is refused and the old link stays.

**A search gives one hit for one video.** A search matches, filters and releases a kept page as the page that it is. One last step then joins the hits of one video. It keeps the hit of the video's Source, or the best kept page when that Source is not in the result. The hit takes the best place among them, and names the other pages with their labels. It keeps what matched in each page that it joins, with the matched frame and its time where the page has them. The step adds no page. So each page in a result passed every filter itself, whether the filter reads a field, the speakers, the file type, a relation, a person or a date. A kept page that stands alone names its video's Source, when the caller may read that one. The service does not fill the places that a join frees.

One function does this, after the release of the hits to the caller, so never on the shared cache. The search, the recalled context and the context pack call it. Passages and units stay results of their own page.

Closest existing option: `emitted_parent`, which shows a frame as its video. Gap: it puts the parent in the page's place before the filters run, in the catalogue, the browse and every ranked lane. A search for a speaker would then ask the captions page, which names none, and miss the recording. So `kept_with` is no link of `emitted_parent`.

### D5. The caption track

**The choice.** `track` is `uploader`, `automatic` or `both`. Without it, the service takes the track that it takes today: the uploader's in the video's language, then the automatic one in the original language, then another track of the uploader. With one, the service takes only a track in the video's language. A translation is not what was said, also when the uploader wrote it. When nothing settles the language, `uploader` takes the uploader's first track, and the page says that the language is unknown, as today.

**The language.** `language` names the spoken language of a video when the site does not settle it. Today such a video gets no automatic captions, because the service does not guess. The `captions` part then names the languages that the site lists, and the agent can ask again with the right one. The header then calls it the language of the video, and says that the request named it. When the site settles the language, another one is refused as a translation.

**What reaches the child.** The `text` step takes both values as two more checked fields. `track` is one of the three names. `language` is the first text of a caller that reaches the child, so it must have the form of a language tag. The child only compares it with the languages that the site lists. It never becomes an option, a path or part of an address. The containment of the child does not change.

**Where a further track goes.** The first track is the original of the video's Source, as today. Each further track is a text original on a kept page (D4), with the same kind of header. Both tracks on one page lose: that page's original may never change, so a later request could not add one.

**How a page states its track.** Each page that this change files states `uploader` or `automatic` in a new field, `caption_track`. A page from `ingest-media-links` lacks it, and nothing writes to that page. A missing field means "read the header": the `Captions:` line says whose captions they are, in one of two fixed sentences. When the line is neither, the track is listed as unknown, and a request for a named track fetches it. A missing field never means the uploader's track, because that would be a guess.

**Which tracks are translations.** The `Language:` line of each header says so. A track "not the language of the video" lists as a translation and answers no request for `uploader`.

**When the uploader's track was not found**, the header of the automatic track gets one more line. It says that the save looked for the uploader's track and found none in the video's language. These lines are a stored format from now on, so a new wording must keep a reader for them.

**Which one the agent reads first.** The uploader's, when it is in the video's language, because a person wrote it. Otherwise the automatic one. The part gives that page as `page`, and lists every track in `tracks` with its label, its language, its state and its page. When the saved header says that the save found no track by the uploader, that track reads `failed` with this reason, until a later call asks for it. `not_fetched` would invite a call that repeats the same search. A page without the line does not show that anyone looked, so there the track reads `not_fetched` and names the call.

**The job.** A further track takes a text job: the comments job of today, with the `text` step in place of the `comments` step and a record of its own. It needs no pointer. It shares the bounds of the comments jobs and the lane of their default reads. A first save with `both` files the first track in its own reply, and the other one follows.

### D6. More comments

**A larger count is a new whole read.** yt-dlp reads from the first comment each time and cannot continue an earlier read. Adding new comments to the old page would mix two dates. So the larger read is filed as a discussion page of its own, with its own date, limits and counts.

**What a saved discussion answers.** Its file records the limits that it was read with: `max_comments`, and the replies for each thread. The newest page whose limits cover the call answers it. A page answers a larger count too when the limit left nothing out: the site stated no more comments than the limit, or the byte limit ended the file. The reply then gives that recorded fact with the date of the read. It does not claim that no more comments exist now. A recorded limit decides, and not the number kept. A read with replies keeps five for each thread, so that number is often below the limit. The service takes these facts from the file, so no job's record is needed. A page without limits, such as one from the person's own download, counts with the number that it kept, and answers no call for replies.

**A limit that the call leaves out** takes the default, or what the newest page records when that is more. So a call for the replies alone, after a large read, reads as many comments as that read. A limit that the call gives is taken as it is, so a read that reached its time limit can be asked again with a smaller count.

**Which page the agent reads.** The part's `page` and `route` are those of the newest discussion that the caller may read. `route` is the whole call that reads the comments, most liked first, as `ingest-media-links` gives it. `earlier` lists the older ones that the caller may read, newest first, each with its date, its counts and its own `route`. Nothing in the reply says that a page was left out. When the caller may read none, the part gives the neutral answer of `ingest-media-links`. When an earlier page answers a call, the sentence gives the counts of that page, and the reply names its entry in `earlier`.

**Every read that brings comments is filed**, also one that brings fewer than the saved page holds. Otherwise the limit would not be recorded, and the same call would read the site again each time.

**The saved page stays.** `discussion` on the video's Source becomes a list, with the newest page first. Its readers already take the first link. The earlier page keeps its place behind it, so an old citation still opens, and the part lists it under `earlier`. The write is made against the value that the job read, and the job looks again when that value has changed.

**The job** is the text job that reads comments today. Its record gains the most that the calls asked for: the largest count, and the replies once a call wants them. A call that meets an open job raises that, in any phase:

- A read that has not started takes the raised limits.
- A read that has started goes on. Its page is filed and linked first, so the person has comments sooner. The job then reads once more with the raised limits.

The write that closes the record checks them, so no call can fall between the last read and the end. A failed read ends the job, as today. So does a stated count of 0, which makes the part `unavailable`. A call for more on a closed record opens it again, without the facts of the earlier page. A stop after the filing and before the pointer ends as today: the next start writes the pointer.

**The time.** A read of up to the row's `count` takes at most 11 minutes, as today. A larger one takes at most 60, in a lane of its own. So large reads wait for one another, and a smaller read or a caption track never waits for them. A read that reaches its limit brings nothing. The part then names a smaller count as the next step, and the kept page stays.

### D7. The removal of the text pages

No part here waits for a removal. But a page of this change must not outlive its video, so task 3.3 extends `remove-saved-source` by four points. While that change is not released, the task edits its design, spec and tasks. After that, it changes the released behaviour.

1. The `kept-with` row carries `erase: with-parent`, the value that removal gives to `parent_media`.
2. Removal follows each link in `discussion`, not only the first.
3. Removal takes a comments page that an open job has filed and not yet linked. Today's first comments page has the same gap. It also takes the pages that hold the earlier texts of a removed page.
4. A kept page can be removed alone. That removal writes no key for the saved address and closes no job of it, because the video stays. Today's removal design does both by address. A discussion goes only with the video's Source.

### D8. Cloud and the supplier

This change switches nothing on for Cloud. A hosted cell takes the same call, keeps the link, and reports each asked part as `not_fetched` with the row's reason and no call.

**A supplier is an entry at the top of the pack and one adapter, and every adapter returns the same document:**

- the details, with whether the video is public;
- each caption track with its kind, its language, whether that is the spoken one, and its times, as written and not translated;
- a page of comments, with their replies only when the call wants them, and the count that the site states;
- or one of the closed causes of failure that the child gives.

So a change of supplier changes no saved page, request, state or sentence. This change has one supplier, the resolver of the personal server. The later Cloud change adds an entry and an adapter, and leaves the parts as they are.

Each kept text names the supplier that gave it: one more line in the header of the captions and of the details, and one more field in the discussion file. A page without it names no supplier, and no reply, card or agent text says which one it was. An earlier release or the person's own download can have made that page.

### D9. Outside this change

- **More replies in a thread, or comments in another order.** No known question needs them. Each would be one more limit in the pack.
- **Other platforms.** Each is a row with `parts` and a test, after its text route is tested.

## Risks

- **A search step that hides a page.** A wrong `kept_with` would join a page with another video. Only the service's jobs write the field, and the commit checks that its target exists.

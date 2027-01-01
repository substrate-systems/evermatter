# Design: all comments of one video on request

## Context

A save of a video files its captions and details as a Source. A job then reads the comments in the site's own order of importance, files them as an Evidence page and writes that page to the Source's `discussion` pointer. The file of a discussion records the limits of its read, the number kept and the count that the site stated.

The reader starts at the first comment each time. It cannot continue an earlier read.

A list in the site's order of importance may end before the count that the site states, so that order alone does not promise all comments. The order from the newest to the oldest can go further, up to the 10,000 that can be kept, and the site can end that list early too. So this change needs both orders. It adds neither a lane of its own nor a longer time: both passes share the one time limit of a read.

## Goals / Non-Goals

**Goals**

- One call brings all comments that the site gives for one video, before or after its first save.
- The same call brings the discussion of a saved video up to date.
- No saved comment is lost or changed by the call.

**Non-Goals**

- A count chosen by the caller, a choice of order or of caption track, or more replies in a thread. Nobody has asked for them.
- A new supplier, or comments on Cloud.

## Decisions

### D1. One word, and no number

```
save_source(title, url, options={"comments": "all"})
```

`"all"` is the only value. The limit of such a read is 10,000, the number of rows that one dataset query reads, so every kept comment stays readable. Another value is refused before any read, and the refusal names the one that counts. So is the option together with content, files or an upload.

A call with a link and no option but `comments` stays a link fetch. Today any option turns it into another kind of save.

**Both orders.** A read of all comments makes two passes: first in the site's order of importance, to the end of that list, and then from the newest to the oldest, until 10,000 comments are there. A comment that both passes bring counts once. The first pass brings what most viewers agreed with, and the second brings what the first leaves out. So one rule holds for a quiet video and for a busy one. Both passes share the time limit of one read. When one of them fails or the time ends, the read fails, and nothing is filed.

When the link names no video whose comments this service reads, the save goes on as it would without the option, and the reply says that no comments are read for this link.

*Rejected: a count from 1 to 10,000.* A count needs rules for when a saved discussion already covers it, and each rule trusts a count that the site stated on an earlier day. With one word the person gets what there is, and the time is bounded as today.

*Rejected: all comments for every save.* It makes each save of a busy video slower and larger, and most videos are never asked about their comments.

### D2. On Cloud the call is refused before the fetch

A Cloud cell reads no comments. The gateway signs a permit only for a link without options, and that stays so: the option belongs to the personal server. So a cell refuses a call with this option before it looks at the permit, files nothing, and names the same call without the option. The sentence says that comments are not read on Cloud. The gateway does not change.

### D3. An explicit call always reads

A person who asks for all comments of a saved video wants what is there now. So the call reads the site again, whatever the saved file holds. It asks the site for its count again too, and never carries the count of an earlier read into the new file.

Two calls close together would read twice. So a discussion that was read as `"all"` in the last hour answers the call, and the reply gives its time.

A plain repeat save keeps its rule: it reuses a readable discussion and reads only what is missing.

### D4. What is filed

The job files what came as a page of its own. Adding only the new comments to the old page would mix two dates in one file.

`discussion` on the Source becomes a list with the newest page first, then every link that was there before, a link that the owner set included. Readers of the field already take the first link of a list. The write is made against the value that the job read. When that value has changed meanwhile, the job reads it again and puts its page before whatever is there.

**A poor read is not filed.** The site can end its lists early. When the new read brings fewer than half of the comments that the first page of the list holds, the job files nothing, and `more` is `failed` with the number that the site gave. When the first page has no number that can be read, such as a page that the owner set or a damaged file, the new page is filed and goes first.

The earlier page is neither moved nor changed, so an old citation still opens.

### D5. A call that meets an open job

One address has at most one open comments job. When its read has not started, the call turns it into a read of all comments.

When a plain read has started, it goes on, and the call waits for it as a repeat save does today. When it ends in that time, the same call opens the read of all comments. Otherwise the reply says that a smaller read is still running and that the same call asks again.

When a read of all comments has started, the call waits for it in the same way, and otherwise reports it as `pending`. It opens nothing.

The record keeps the limit beside the bytes that were read. A restart files those bytes with their own limit and does not read again. A restart during the read starts it again from the first comment.

### D6. What the reply says

The `comments` part speaks of what can be read now. The new read has a place of its own, `more`:

| Situation | `comments` | `more` |
|---|---|---|
| Nothing saved yet, the read is running | `pending` | absent |
| Nothing saved yet, a plain read is running and does not end while the call waits | `pending` | `not_fetched`: a smaller read is running, with this call |
| A discussion is saved, the new read is running | `present`, with the saved page | `pending` |
| The new read came | `present`, with the new page, its counts and its date | absent |
| The new read failed, reached its time limit or brought far fewer | `present`, with the saved page | `failed`, with the reason and the next call |
| The vault has 20 comments jobs open | `present`, with the saved page | `not_fetched`, with that reason |
| The first page comes from a plain read and the site stated more comments than it keeps | `present`, with both counts | `not_fetched`, with this call |

The offer in the last row compares two numbers that every discussion file holds already. It does not say that the missing ones can all be had: some may be replies beyond the five that are kept in a thread. The file of a read of all comments says that it is one. After such a read, `more` never names the call as a way to get a larger one, because there is none.

`other_pages` lists the other pages of the list that the caller may read, each with its date and its counts. A caller from whom something could be withheld gets the same neutral part as today, without `more` and `other_pages`. Its call reads what a plain save reads, and the reply says that only the owner can ask for all comments.

### D7. How an agent reaches the added comments

The ready call in the reply sorts by likes and reads the first rows, and most added comments have few likes. So after a read of all comments, the next step leads with the filter by word, which the reply already names as its second way: one call for each subject of the person's question, and the sorted rows only for the general mood.

### D8. What the agent is told

The media skill gains two rules:

- Ask for all comments only when the person wants them, or when the question is about what viewers say and the reply shows that the site has clearly more than the page holds.
- When you report what viewers say, say where they agree, where they dispute the video and what they add, each apart from what the video claims. Say how many comments you read, and how many the site states when the part gives it.

The second rule needs nothing else of this change, so it ships first.

## Risks / Trade-offs

- **The added comments may change few answers.** Nobody has measured it. The option exists because a person asked for it, and the agent uses it only under the first rule of D8, so a video that nobody asks about costs nothing more.
- **Two pages hold many of the same comments.** A search can find both. Each states its date, and the Source names the one to read first.
- **Two passes may need more time than one read has.** The limit stays as it is for a plain read. When it ends the second pass, nothing is filed, also not what the first pass brought. Task 3.1 reads one real video with more than 10,000 comments before this ships.
- **The newest comments of a very busy video fill the 10,000.** What lies between them and the ones that the site ranks highest is not read. The reply gives the number kept and the number stated.

## Migration

None. A pointer with one value stays as it is until a new read adds a page. An older release reads the first link of a list.

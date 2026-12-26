# Design

## Context

`fitted_recall` cuts a compact recall. Before the cut it takes the room of the save notices off the size, in the longest of four forms. It tries a shorter form only when the reply then holds more of what the turn reached. The standing lines do not count there, so the notices keep their length while wishes go.

`recall_fit` cuts the rest in one fixed order. The shortest form of the saving policy is a part of the status and stands outside that order. The key `durable` comes into the shortest form with the change `keep-an-idea-said-in-passing`, and so it stands outside the order too.

A caller on Evermatter Cloud gets no `save_notice`. Its counts and names are in the block alone.

## Goals and non-goals

Goals: a cut reply loses as few standing lines as possible to these two texts, and nobody loses the news that a save failed.

Non-goals: what counts as failed, how a save is cleared, how long a save is named, and the notices of every other reply.

## Decisions

### 1. Two forms and no level between them

A reply that is not cut beside the whole notices keeps them. Every other compact reply gets the short field, also when only the saving policy was shortened. The levels between go, because each of them would need the same rules for reading back, and each of them takes room that a standing line could have.

"Every cut reply" is simpler than "when a find or a wish needs the room": the form no longer depends on what the cut could win, so a reply is cut twice at most, and two processes choose the same form from the same packet.

### 2. One field with two counts

With saves to report and nothing to name, the field is:

```json
{"failed": 3, "unconfirmed": 1, "summary": "Tell the person only beside a save or if asked. Before you call one saved or resend it: inspect_memory(operation='review.queued_write')"}
```

- The two numbers stay apart, because a failed save is known not to be stored and an unconfirmed one may be stored.
- The sentence is the same for every number. To look first is right for a failed save too, because the review says what to correct.
- Queued saves count under `unconfirmed`, as in today's sentence.
- The numbers come from the notice where the caller has one, and otherwise from the block. The block's facts have no number of unconfirmed saves today, so they get one.
- When the kept saves are full, today's sentence on that follows the summary.

### 3. The newest save keeps its name

```json
{"failed": 2, "unconfirmed": 0, "newest": {"title": "Bread for the week", "state": "failed", "why": "baked_on: not a date", "ref": "…"}, "summary": "Tell the person of the newest one. Before you call one saved or resend it: inspect_memory(operation='review.queued_write')"}
```

A kept save has `redeem` with its whole call in the place of `ref`. The call holds the reference, so the reference does not stand twice.

The title is cut after 60 characters and the reason after 100, each with a mark that it was cut. Today's limits are longer, and at these a single name can cost several wishes. What to change about the save is never shown in part: when it does not fit in the reason, the review gives it.

Only one save is named. A second name takes the room of a wish, and it adds little: the person hears that saves failed, the count says how many, and the review names each. The newest is the one that the person most likely still has in mind.

### 4. An unconfirmed save is named only while it is new

Today an unconfirmed save is named for as long as nobody looks, because it has no naming window. In a cut reply that would cost a wish in every recall, without an end. So here it is named for as long as a failed save is, counted from the time its outcome was lost. After that it stands in the count. The instruction to look first holds for the count as well, so nothing that protects against a second copy is lost. A reply that is not cut names it as before.

### 5. "Not checked" is a state

```json
{"state": "unknown", "summary": "Earlier saves could not be checked. Do not call them saved."}
```

Today's sentence says that the check failed and then forbids to call the saves saved. The short one says both. When one of the two reads ended and found a new failure, `newest` stands beside the state, still without a count.

### 6. The whole form still reaches the person

- A recall never writes. The short field does not mark a save as told and does not move its window or its retirement, so the next reply decides afresh.
- The whole notices stand in the reply to every save, in every other owner's reply that has them today, in a recall in full detail and in every recall that is not cut.
- The review lists every counted save. The short field names the review's call each time that it gives a count.

What is lost: a person who only asks, and whose replies are all cut, hears of an older failure only when they ask or save. That is the purpose of the sentence in decision 2, and today's sentence on older failures asks for the same.

### 7. The place of the key `durable`

The key becomes a step of its own in the order of the cut, after the owed profile entries and before the first half of the stance. That is the whole rule: a step never refuses a reply, and what goes earlier gives way to the key.

- The shortest form of the policy then holds the disposition and the link setting, as before the key.
- The key goes only when the policy is already in its shortest form, because the longer text goes far earlier in the order.
- The dates of the day's items give way to the key as they do to an owed line. Without that, a day with plans takes the key's room.
- `omitted` needs no new name. The policy is in its shortest form whenever the key is missing, and `omitted` names it then.

Two other places were tried. As the first part to go and the last to come back, the key finds no room, because the leads that come back first fill it. As a part of the status, it can cost a wish, and it can refuse a small reply.

### 8. Reading the short field back

Two processes that answer one recall are compared. The comparison reads each notice back into facts. The short field gets its own reader beside those of the whole forms, and the readers of the levels that go are deleted. `user_summary` of a short reply says nothing of saves, so nothing is taken out of it. When one side is short and the other whole, only the counts and a save that both name can prove a difference; everything else is undecided, because the size alone can cause it.

The native read engine builds neither text and needs no change.

## Risks

- **An agent treats a count as unimportant.** The sentence asks to look before a save is called saved or sent again, and the newest failure keeps its name. The check with a model covers both cases (task 5.4).
- **A cut reply that names a save can still cost a wish on a day full of plans.** Accepted: news of a save that failed a minute ago comes before the last line of the stance. It ends with the naming window.
- **Three other open changes hold the same requirements.** Task 1.1 names the order of the archives and who refreshes what.

## Migration

None. Nothing is stored in a new form, and a client that knows neither field reads the reply as before. To undo the change, revert the pull request.

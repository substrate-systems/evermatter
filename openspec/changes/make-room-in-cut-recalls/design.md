# Design

## Context

`fitted_recall` cuts a compact recall. Before the cut it takes the room of the save notices off the size, in the longest of four forms: whole, without refusals, without redeem calls and settle steps, without titles. A shorter form is taken only when the reply then holds more leads, rules or rows. Standing lines do not count there.

`recall_fit` cuts the rest in one fixed order. The shortest form of the saving policy is a part of the status and stands outside that order, and the key `durable` stands in it since `keep-an-idea-said-in-passing`.

A caller on Evermatter Cloud gets no `save_notice`. Its counts and names are in the block alone.

**Wish**, in this change: a stance line in the first half of the stance's own bound (item 28 of "The complete order"). The other stance lines and the profile entries that the caller does not hold are owed lines, but no wishes. They count after the wishes when the form of the notices is chosen (decision 3).

## Goals and non-goals

Goals: old failures cost fewer wishes; none on a full day is later work; no other notice costs a wish while it has a shorter form; nobody loses the news that a save failed or is not confirmed.

Non-goals: new words for a state that asks the person or the agent to do something, what counts as failed, how a save is cleared, how long it is named, and the notices of every other reply.

## Decisions

### 1. One sentence in a cut reply

Widened on 1 January 2027: every cut reply takes one sentence, also beside newer failures, unconfirmed saves and a full cap, whose own line stands with it. The longer notices took the room of rows that the turn had found. The sentence keeps apart the unconfirmed saves, the failed ones, those done with a failed follow-up and the queued ones. An unconfirmed save is every chat's to tell of, and is not called saved or sent again before a look; the rest only by the chat that sent them, or when asked. It names the review, which holds each reason. One case keeps the whole block: partial coverage without a notice, where nothing else gives the block's saves. The text below is the reasoning for old failures, which still holds for them.

```json
{"save_notice": "4 saves failed in 7 days, maybe in another chat. Tell only beside a save or if asked: inspect_memory review.queued_write",
 "unsettled_writes": {"failed": 1, "diagnostics": {"other_logins_failed": 3}}}
```

A failure past its window has no title, no reference and no refusal in today's texts either. What they still say is a count, a route and the request to leave it out of an answer about something else. The sentence says the same once. So this state can be short without taking away anything that protects against a second copy.

**Why it stands in `save_notice`.** The two reads count different things. The notice counts the saves of one client registration, across its sign-ins, and leaves out what failed more than seven days ago. The block counts one sign-in. With a save under an older access identifier it also counts saves that are older than seven days or whose age it does not read, and some of these may have landed. Only the notice's number is true in a sentence that says "in 7 days" and "failed". The notice also needs no last login check.

- **The block keeps its numbers**: `failed`, `kept`, `other_logins_failed` and `coverage: partial` with its older saves, where they are not zero. They are for the operator and for the comparison of two processes. They stand beside the sentence and have no words of their own.
- **A reply without a notice** has the sentence in the block, with the block's number, where the list is complete: then the block leaves out what is older than seven days, too. With partial coverage it keeps today's whole block.
- **The call** is spelled for the surface that serves the reply, as today's route is. Task 5.3 measures the whole field with two digits in both numbers, first of all, and also at the room that a signed login keeps free.
- **The next step beside `other_logins_failed` is left out here only.** It is a command for the machine that holds the vault, and every reply with today's notices gives it.
- **Where the last login check withholds the block**, the unknown block takes its place, and it is longer than the numbers. It adds nothing to `user_summary`. The fit keeps that room free for a login that has such a check. This is the price of a true reply: the sentence frees less room there.
- **More room is not always a better reply.** The cut puts parts back in a fixed order, so a little more room can keep the rows of a full day, and a lead then has no place. `fitted_recall` therefore compares two replies by decision 3: the one that was cut beside the whole notices and the one that is cut beside the sentence. The better one goes out, with the sentence in either case.

### 2. Which replies still have the longer forms

A reply that is not cut carries both notices whole. Of the cut ones, only partial coverage without a notice does, and there the shorter forms of decision 3 step in. One short text for every other state replaced them on 1 January 2027: the room went to notices while found rows were left out. What protects against a second copy stays in the sentence.

### 3. A wish makes a shorter form step in

Each form of the notices leaves a different room, so each can give a different reply. The reply that lacks least is the best one, and of equal ones the longest form is taken.

**The order** is that of "The complete order" in `context-activation`, for the shortest status and from its end back to item 24. So what the cut keeps longest decides first. The key `durable` (27) does not count, as in the comparison of the dates. Where two replies lack the same of these, today's counts decide: the blocks that the turn reached, then their items and rows. The code reads the order from the steps of the cut, and this text does not repeat it: a second list would contradict a requirement on the cut as soon as one of the two moves. So:

- a shorter form steps in for a wish and for every other owed line. It costs only what the cut gives up earlier than the part that it brings back;
- where one form has room for the only lead and another for a rule, the lead decides, as in the shortest status. So a larger reply never loses the first lead that a smaller one holds, except to a row found by its name;
- a row found by its name is the best proved find. `find-rows-by-their-name` keeps its collection and the call that reads it, and these decide before the first lead. This change places the rows themselves, which decide before a wish;
- the owed profile entries, the third lead and the later stance lines count too. Without them, two replies with the same leads and wishes would be equal, and the one with more room can hold the rows of a full day in the place of a profile;
- the form without titles steps in for each of these too. The count, the way to the review and the sentence on unconfirmed saves stay in every form, and "for a find without room, titles yield" holds as before.

The other choice was to let titles yield only to a find. It keeps more titles and gives back fewer wishes, because the line with the title is the longest part that is left at that level.

### 4. The settle step once

The first two forms give the whole settle step for each unconfirmed save. Now the step stands once, before the lines of the saves that share it, in the words that it has for a save without a title ("its target"). A lead-in says how it is meant: "For each of these 3 saves, one by one:". Without it an agent could check one target and send all three again. In the block, `next_step` stands once beside `saves` only where all entries with `committed: null` share it, and it begins "For each save here with `committed: null`, one by one:", because the list also holds failed, kept and queued saves. Where two steps stand, each entry keeps its own. A caller on Evermatter Cloud gets only the block. In the notice, a save with another step has its own group. With one unconfirmed save the text is as before. The words belong to the changes on settling and are not touched here.

### 5. The place of the key `durable`

The key becomes a step of its own in the order of the cut, after the owed profile entries and before the first half of the stance.

- It gives way to a wish, a rule in force and the first two leads, and to all that goes after these.
- The third lead, the stance lines after the first half and the owed profile entries give way to it. That is the cost: a reply on a full day can lose one of them for the key.
- The dates of the day's items do not go for the key. They go for an owed line, as `keep-owed-lines-longer-than-later-leads` says, and the key does not count in that comparison. A day with plans can so keep its dates and lose the key. Where the key takes the room of an owed line, the dates can go for that line, as they do for every missing one.
- A step never refuses a reply, so a small reply without room for the key comes without it.
- `omitted` needs no new name: the policy is in a shorter form whenever the key is missing, and `omitted` names it then.

### 6. Comparing two processes

The comparison reads each notice back into facts. The short sentence gets a reader of its own beside those of today's forms. Two short sentences with different counts differ. When one side is short and the other whole, the counts of old failures can prove a difference, and equal counts leave the pair undecided, because the size alone can cause it. A sentence that counts other saves beside whole notices is left undecided, because the two count them another way. The native read engine builds neither text and needs no change.

## Requirements that this shape touches or leaves

| Requirement | This change |
|---|---|
| "Save notices give way to a recall's answer" (`settle-saves-in-the-sending-conversation`) | Modified: a wish counts, and the settle step stands once. "Titles SHALL yield" for a find stays. The one short sentence of a cut reply is an exception to the words on how to clear saves: it names the review alone, and the review gives them. |
| "A failure stops being announced a week after it failed" (`land-every-valid-save`) | Modified: the short sentence says "in 7 days" for "in the last 7 days". What it counts stays. |
| "A reply with leads holds the first one before the owner's approaches" (`keep-owed-lines-longer-than-later-leads`) | Modified: the first lead can give way to a row found by its name, also in a larger reply. `find-rows-by-their-name` keeps the collection and the call of that row before any lead that shares only words with the turn. |
| "Every owner reply carries a save notice" (`land-every-valid-save`) | Modified: its scenario "Failed rows from an earlier release count" gives the words "3 saves failed; see review." for each reply, and now excepts a cut recall's short sentence, which gives the same number in other words. The short sentence is the notice, with the notice's own count. |
| "Two states limit the window" (`settle-saves-…`) | Modified: the route may stand in the sentence. The block keeps the number and the coverage mark that it demands. Where that number would have to stand in the sentence, the whole block stays. |
| "The day's items shorten for an owed line" (`keep-owed-lines-longer-than-later-leads`) | Modified: the key `durable` does not count in its comparison. |
| "Other owner logins see only a count of failed saves" (`unify-durable-write-receipts`) | Modified: beside the short sentence the number stands without the next step. |
| "The originating login owns connector receipt disclosure" (`settle-unknown-save-outcomes`) | Untouched. The block keeps its coverage mark, and the review marks its list as partial. |
| "The unsettled block keeps the way to every counted failure" (`settle-saves-…`) | Modified: the route may stand in the sentence in `save_notice`. |
| "The unsettled block applies the same window as the notice" (`settle-saves-…`) | Untouched. The window and the retirement decide which state it is, and both fields still stop naming a save on the same reply. |
| "A reply's summary speaks only of saves inside their window" (`settle-saves-…`) | Modified: beside the sentence in `save_notice` the block has no summary. Old failures add nothing to `user_summary`, and the sentence has the count, the route and the words on another conversation. A mixed reply that is cut takes the sentence too. |
| "A named failure is withheld when the final login check cannot confirm the login" (`name-every-failed-save`) | Untouched. The reply still has the count line alone; for old failures that line is the short sentence. |
| "A failed save is named on its sender's next owner reply" (`settle-saves-…`) | Untouched. The sentence is the one count line with the route. |
| "After the window the unsettled block keeps an exact count" (`settle-saves-…`) | Modified: the route may stand in the sentence. The block stays, with its exact count. |

## Risks

- **An agent takes the short sentence for unimportant, or repeats it unasked.** The check with a model covers both (task 5.4).
- **A title is missing where the person would want it.** In a cut recall the title of a new failure gives way to a wish or another owed line, as it did to a find before. The reply to the next save and every recall that is not cut name it, for as long as its window lasts.
- **Five other open changes hold the same requirements, and a sixth holds the row found by its name.** `keep-every-write-attempt` holds one of them too, and `land-every-valid-save` archives after it. Task 6.3 names the order of the archives and who refreshes what.

## Migration

None. Nothing is stored in a new form, and a client that knows neither field reads the reply as before. To undo the change, revert the pull request.

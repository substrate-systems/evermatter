# Design

## Context

`fitted_recall` cuts a compact recall. Before the cut it takes the room of the save notices off the size, in the longest of four forms: whole, without refusals, without redeem calls and settle steps, without titles. `_finds` compares what the reply then holds, and a shorter form is taken only when the reply holds more leads, rules or rows. Standing lines do not count there.

`recall_fit` cuts the rest in one fixed order. The shortest form of the saving policy is a part of the status and stands outside that order, and the key `durable` stands in it since `keep-an-idea-said-in-passing`.

A caller on Evermatter Cloud gets no `save_notice`. Its counts and names are in the block alone.

**Wish**, in this change: a stance line in the first half of the stance's own bound (item 28 of "The complete order"). The other stance lines and the profile entries are owed lines, but no wishes.

## Goals and non-goals

Goals: old failures cost no wish on a full day; no other notice costs a wish while it has a shorter form; nobody loses the news that a save failed or is not confirmed.

Non-goals: new words for a state that asks the person or the agent to do something, what counts as failed, how a save is cleared, how long it is named, and the notices of every other reply.

## Decisions

### 1. One sentence for old failures, and only for them

```json
{"unsettled_writes": {"summary": "3+ saves failed in 7 days, maybe in another chat. Tell only beside a save or if asked: inspect_memory review.queued_write", "diagnostics": {"other_logins_failed": 2}}}
```

A failure past its window has no title, no reference and no refusal in today's texts either. What they still say is a count, a route and the request to leave it out of an answer about something else. The sentence says the same once. So this state can be short without taking away anything that protects against a second copy.

- The seven days are in the sentence because an older failure is no longer counted. That takes the place of the sentence on older saves in the review, which is due only beside saves that the notice names.
- The plus sign means "at least" and stands there only when the caller's list may leave out saves of older access identifiers. It takes the place of `coverage: partial` and its explaining text; the review gives both.
- The call has the short spelling that the hooks use already. The whole field has a length limit that the measurement of task 5.3 sets, and this wording meets it with two digits in both numbers.
- `diagnostics.other_logins_failed` stays as a number, and not in the sentence, because the agent repeats the sentence and no chat can act on another login's save. The next step beside it is left out in this field only: it is a command for the machine that holds the vault, and every reply with today's notices gives it.
- Each field keeps its own count: the block's per login, the notice's per client registration.

### 2. Every other state keeps its words

A failure inside its window, an unconfirmed save of any age, a landed save whose follow-up failed, a waiting queued save, a full kept cap, a failure that no login owns yet and a read that did not end keep today's texts and today's shorter forms. One short text for these too was tried on paper. It would drop the words that keep an unconfirmed save from being sent twice, and it would need new rules for each state.

### 3. A wish makes a shorter form step in

`_finds` compares in this order: a find or a rule at all, as today; then the rules in force, the first two leads and the wishes; then today's counts. The longest form with the best result is taken. So:

- a shorter form steps in for a wish and never costs a rule or one of the first two leads;
- the form without titles steps in for a wish too. The count, the way to the review and the sentence on unconfirmed saves stay in every form, and "for a find without room, titles yield" holds as before;
- where no form holds one more wish, rule or first lead than another, the choice is today's. A small reply, where no wish fits, so behaves as before.

The other choice was to let titles yield only to a find. It keeps more titles and gives back fewer wishes, because the line with the title is the longest part that is left at that level.

### 4. The settle step once

The first two forms give the whole settle step for each unconfirmed save. Now the step stands once, before the lines of the saves that share it, in the words that it has for a save without a title ("its target"). A save with another step has its own group. With one unconfirmed save the text is as before. The words belong to the changes on settling and are not touched here.

### 5. The place of the key `durable`

The key becomes a step of its own in the order of the cut, after the owed profile entries and before the first half of the stance.

- It gives way to a wish, a rule in force and the first two leads, and to all that goes after these.
- The third lead, the stance lines after the first half and the owed profile entries give way to it. That is the cost: a reply on a full day can lose one of them for the key.
- The dates of the day's items do not go for the key. They go for an owed line, as `keep-owed-lines-longer-than-later-leads` says, and the key does not count in that comparison. A day with plans can so keep its dates and lose the key. Where the key takes the room of an owed line, the dates can go for that line, as they do for every missing one.
- A step never refuses a reply, so a small reply without room for the key comes without it.
- `omitted` needs no new name: the policy is in a shorter form whenever the key is missing, and `omitted` names it then.

### 6. Comparing two processes

The comparison reads each notice back into facts. The short field gets a reader of its own beside those of today's forms. Two short fields with different counts differ. When one side is short and the other whole, the counts can prove a difference, and equal counts leave the pair undecided, because the size alone can cause it. The native read engine builds neither text and needs no change.

## Requirements that this shape touches or leaves

| Requirement | This change |
|---|---|
| "Save notices give way to a recall's answer" (`settle-saves-in-the-sending-conversation`) | Modified: a wish counts, and the settle step stands once. "Titles SHALL yield" for a find stays. |
| "Every owner reply carries a save notice" (`land-every-valid-save`) | Modified: not beside the short field. |
| "Other owner logins see only a count of failed saves" (`unify-durable-write-receipts`) | Modified: the short field gives the number without the next step. |
| "The originating login owns connector receipt disclosure" (`settle-unknown-save-outcomes`) | Untouched. The plus sign marks the count as a minimum, and the review marks its list as partial. |
| "The unsettled block applies the same window as the notice" (`settle-saves-…`) | Untouched. The window and the retirement decide which state it is, and both fields still stop naming a save on the same reply. |
| "A reply's summary speaks only of saves inside their window" (`settle-saves-…`) | Untouched. Old failures add nothing to `user_summary`, and the block's `summary` still has the count, the route and the words on another conversation. A mixed reply has today's texts. |
| "A named failure is withheld when the final login check cannot confirm the login" (`name-every-failed-save`) | Untouched. The reply still has the count line alone; for old failures that line is the short sentence. |
| "A failed save is named on its sender's next owner reply" and "After the window the unsettled block keeps an exact count" (`settle-saves-…`) | Untouched. The sentence is the one count line with the route, and the block stays with an exact count. |

## Risks

- **An agent takes the short sentence for unimportant, or repeats it unasked.** The check with a model covers both (task 5.4).
- **A title is missing where the person would want it.** In a cut recall the title of a new failure gives way to a wish. The reply to the next save and every recall that is not cut name it, for as long as its window lasts.
- **Five other open changes hold the same requirements.** Task 1.1 names the order of the archives and who refreshes what.

## Migration

None. Nothing is stored in a new form, and a client that knows neither field reads the reply as before. To undo the change, revert the pull request.

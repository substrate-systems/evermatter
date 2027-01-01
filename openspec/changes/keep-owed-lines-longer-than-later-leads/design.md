# Design

## Context

`recall_fit` cuts the default connector reply to `max_chars` (6,000 characters by default, clamped to 500 to 8,000). It reads the packet that an engine released. It gives up blocks in a fixed order, `_STEPS`, until the rest fits, and then puts back what still fits, the most wanted first. Today the stance goes directly after the map, before the notices, the saving policy, the rows and every lead. The domain profiles go a few steps later, also before every row and lead.

The stance is the set of lines on the global profile and on pages marked for it. It and the domain profiles are session context: a caller that returns its continuity token gets them once, and again when they change. Each has a bound of its own beside `max_chars`: the shipped values are 1,600 characters for the stance (`budgets.stance_max_chars`), and 2,400 for all domain profiles of one reply together. The stance's bound counts each line as a hook renders it, with its reference.

The examples below use an invented person who never uses exclamation marks and gives prices with tax.

## Goals / Non-Goals

**Goals:**

- A standing line that the caller does not hold arrives before a fourth lead does. The profile of the subject at hand and the first half of the stance arrive before a third.
- The day's agenda items and the first two leads are not the price of it. The dates of these items can be (decision 12).
- A reply that lacks a standing line says so, with a count, and says how to get it.
- A caller that returns its token has every standing line that was served for its subject after two calls.

**Non-goals:**

- Moving lines that were saved earlier, or what a save says about its reach. That is a change of its own, and nothing here needs it.
- Lines with the trait `standing` (decisions and constraints). They have the rules block.
- A project that touches no domain and names no workspace: no profile is served there, so none is owed.
- A smaller size for the fields that no step cuts, and shorter entries of the turn's own part. **This is the follow-up of this change**, as a change of its own after the release. A trial in memory cut the summary, the entries and the day's items together, and then met all three limits for lines that a day with plans misses here (decision 12). It costs the titles of leads that the reply does not hold and the agenda's counts in the summary, and of each entry its kind, its record's path and the sentence on its use. It takes fields out of the reply's contract, and it has not run on the recordings.
- A change to the ranking of leads.

## Decisions

### 1. What is owed

A **stance line** is owed when the released packet's `stance` block holds it and the block's state is not `unchanged`. A **profile entry** is owed when `domain_profiles.profiles` holds it with at least one line and the entry's state is not `unchanged`. Today the one such state is `ready`. The definition reads the lines, not the name of the state, so a later state that also carries lines is covered without a change here. This change adds no state.

Not owed: a block or entry that is `unchanged`, `empty` or `unavailable`, and a block that only names entries which did not fit its own bound. Positions and every other block are not owed.

The fit decides this from the packet alone, so any engine's packet gives the same answer.

### 2. The order of giving up

First to go first. Each step is taken only when the reply is still too long after all steps before it.

1. The second reference of each lead (decision 10). **New.**
2. A block that this list does not name.
3. The text (`about`) of a rules block that was checked and holds no rule.
4. `owner_page`.
5. `related`.
6. `domain_registers`.
7. The general list of `skills`, which becomes the turn's own items and a count.
8. `map`.
9. `learning`.
10. `vocabulary_delta`.
11. `episode_due`.
12. The longer text of `capture_policy`, down to its shortest form and never below it.
13. The entries of `domain_profiles` in state `unchanged`, and the whole block when no entry in it is owed.
14. `relevant_due_refs`.
15. The turn's own `skills`.
16. The text of every other rules block. Beside a rule, one sentence on its use stays. A block that could not be read keeps its state and reason.
17. `records`, by whole collections.
18. `subject_records`, by whole collections.
19. `positions`, from the end.
20. The leads after the third, from the end. **New.**
21. The rows of `agenda` other than those for `today` and `overdue`: they become counts, that of the agreed follow-ups with a short rule. That count is the fallback for the rows of the follow-ups: it goes before the other rows, but only where none of its own rows stands. While one does, this frees nothing (decisions 4 and 11). **New.**
22. The definitions of the categories in `domain_profiles` (decision 5). **New.**
23. What the rows of `agenda` for `today` and `overdue` say beside title, state and id, only where an owed line is missing and the reply then holds more in this order (decision 12). **New.**
24. The owed stance lines beyond the first half, from the end (decision 3).
25. The third lead (decision 3).
26. The owed profile entries, whole, from the end.
27. The first half of the owed stance, from the end.
28. The second lead.
29. A rules block that holds no rule.
30. The owner's approaches for the task (`methods`), then the first lead.
31. The rules in force, from the end.
32. `anchors`.
33. `ambiguity`.
34. `turn_slice`.
35. In the shortest status only, the first lead goes here and not at 30.

**What no step cuts** is the status: `user_summary`, `limits`, `next_action`, `later_turns`, `store`, the abstention, `continuity`, the caller's unsettled saves, an order to discard held skills, the agenda's rows for `today` and `overdue`, each with at least its title, state and id, with its counts and unchecked coverage, `capture_scopes`, and the shortest form of `capture_policy`. It can shorten (decision 4).

So an owed line goes after everything except (a) the status, (b) the rules in force, or the small block that says that no rule is, (c) the first two leads with the owner's approaches, and (d) `anchors`, `ambiguity` and `turn_slice`. The stance lines beyond the first half also go before the third lead. The block without a rule stands behind the owed lines on purpose: step 3 has taken its long part, and the rest tells "checked, none" from "not checked".

The approaches keep their place between the first and the second lead, and they do not count as leads. "The first two leads" are therefore the first lead, the approaches and the second.

**Putting back.** The freed room goes back in the reverse order. A block's items come back from the front, and a block stops at its first item that does not fit. So after the second lead come the first half of the stance, the owed profile entries, the third lead, the rest of the stance, the definitions, the agenda's other rows, the count of the agreed follow-ups where none of their rows fits, the leads after the third, the positions, the rows, and so on up the list. The agenda's other rows leave together and come back one by one: the awaited items, the next days, what ended, then the agreed follow-ups, the first of them with their rule. So a lead after the third never takes the room of the next row. One long row holds back the shorter rows behind it, as in every block, and later leads can take that room. A part can come back where the one before it is too long for the room: a reply without room for a whole profile entry may hold the third lead, or more of the stance. One thing departs from the reverse order on purpose: the dates of the day's items come back before anything else (decision 12). Two things do not come back: the second reference of a lead, and the whole form of the sentence on missing lines once it took its short form (decision 6). The room of that form goes to the lines that it is about.

**Two things come back earlier.** A reply takes the shortest status to make room for a find, a lead or a rule. The plain reverse order gave this room to the owed lines first: in the comparison of proof 7 a small size could then become a refusal, or lose a rule that the old version held. So:

- In every form of the status, a block of rows comes back first when the reply with it is no longer than the reply without it. A cut block of rows costs the sentence that sends the agent to `query_records`, and a short block can be shorter than that.
- In the shortest status, when the reply would still hold nothing that the turn reached, all that the turn reached comes back before any owed line. A form that is tried again for a row to raise (decision 4) does the same until it holds as much as the form that it replaces.

Otherwise the longer forms of the status keep the plain reverse order, which is the order that was measured.

**The search** takes the first step after which the reply fits, and tries the steps in their order. Today it halves the range, which is right only while each step makes the reply shorter. The sentence of decision 6 can be longer than the line that it reports, so a reply can grow by one step. The list is short, so trying the steps in order costs little.

### 3. The stance against the profiles

A full stance and a touched profile can be too long to fit together. The order between them has three parts: the stance lines beyond the first half go first, then the profile entries, then the first half of the stance. The third lead stands between the first two parts.

- The profile belongs to the subject of this very turn, and is asked for by this message.
- The first half of the stance stays in the reply longer than any profile does, so a reply that owes both never drops the wishes for every chat first.
- A caller with a token gets the rest on its next call. The profile was held whole then, so it is `unchanged` and owes nothing, and the stance has the room for itself.

**Why the third lead gives way.** A lead is one page more to open, and the next call with the token brings it back. The approved lines of this subject decide how this answer reads. So the third lead goes before the profile entries and the first half of the stance, by its place in the order on every call.

The **first half** is measured in the unit of the stance's own bound. The lines count from the first, each as that bound counts it, and those that together stay within half of `budgets.stance_max_chars` belong to it. The first line always does, also when it alone is longer. The packet does not carry the bound, so the seam reads it from the vault's conventions, as it already reads the room for the turn's own skills.

The two calls with a full stance and one small profile:

| call | token | the packet owes | the reply holds |
|---|---|---|---|
| first | none | the stance and the profile | two leads, the first half, the whole profile, then the third lead and as much of the rest as fits |
| second, same subject | names the profile, not the stance | the whole stance | the whole stance, and the third lead again |

If the first reply gave up a profile entry too, the room of that entry can bring back the whole stance. Then the token names the stance, and the second call has room for the profile. Where the reply held neither whole, the token names neither, and the second call has the same order again. `limits` then says each time what is missing and which larger recall brings it.

### 4. The agenda and the forms of the status

The person may ask nothing but "What do I have on today?". Then the leads are noise and the day's rows are the answer. So the rows for `today` and `overdue` are part of the status: they outlive the owed lines and the second and third lead. The other rows, for awaited items, the next days and the agreed follow-ups, are step 21. They come back row by row while the room lasts (decision 2), and the counts cover the rest. The count of the agreed follow-ups needs a rule beside it, so without their rows it stays with a short one, while there is room (decision 11). So "What is on this week?" can get a number where it gets rows today, in a reply that must be cut. The scenario "An untopical question gets the agenda" says so from now on.

The status has three forms, and two more for an agenda that marks rows to raise:

1. **whole**;
2. **without the day's rows**: the agenda is down to its counts, the number of rows not shown, and its unchecked coverage;
3. **the shortest**: also `user_summary`, `limits` and `next_action` are one short sentence each.

The two further forms stand between 1 and 2: the agenda without the dated rows that carry no mark, then without the agreed follow-ups too. A row to raise outlives the owed lines: where a form without rows would win, a form with them takes its place when it holds as much once the owed lines give way (requirement "A row to raise outlives the owed lines").

The fit takes the longest form with which the reply holds the most of three things: something that the turn reached, the first lead, a rule in force. With `find-rows-by-their-name` a row found by its name is a fourth. Where the numbers are equal, the first lead counts before that row, and that row before a rule. No owed line joins that comparison, because step 21 already gives owed lines the room of the other rows. One thing leaves it: today one of the turn's own skills can also cost the agenda its rows. That would let a skill, which goes at step 15, take the day's items, so it no longer counts here.

The sentence that says which of a plan's items the agenda shows gets a third wording for an agenda that holds only the day's rows: "The agenda shows only items of <names> for today or overdue, and counts for the rest." With some of the other rows back it says: "The agenda shows only some items of <names>, and counts for the rest." Where all agreed follow-ups left with their count, both end before ", and counts for the rest", because the reply holds no count of them. The sentence does not name them either: the open change `surface-agreed-follow-ups-in-recall` saw that a model took a count of them without their rule as leave to mention the items in a crisis.

Where the day's rows stand without their dates (decision 12), the sentence says so: "The agenda shows only item titles of <names> for today or overdue, and counts for the rest." With some of the other rows back, " Items for today or overdue stand without dates and plan." follows the sentence that stands there. The first is short on purpose, because a longer one took the room of an owed line.

An owed line is not something that the turn reached. A reply that holds the stance and nothing of what the recall found is no answer, so the size doubles until one is (`keep-what-a-turn-needs-in-recall`).

### 5. The short wording

A reply that fits as released is not touched. As soon as it does not fit, the fit words the owed blocks shortly, before it takes any step. This is unconditional: it does not depend on whether the shorter words save a line. When the rewording alone makes the reply fit, nothing was given up: `omitted` is absent and the status stays as it was.

**The stance.** Lines of one page share one item with the page's ref. The page's ref is the line's ref up to the `#`. The lines keep their order and their exact text. Packet:

```json
{"items": [
  {"ref": "evermatter://memory/<page>#unit-<a>", "text": "Never uses exclamation marks."},
  {"ref": "evermatter://memory/<page>#unit-<b>", "text": "Gives prices with tax."}
]}
```

Cut reply:

```json
{"items": [
  {"ref": "evermatter://memory/<page>", "lines": ["Never uses exclamation marks.", "Gives prices with tax."]}
]}
```

A line with a review date shows it at the end of its string, as the hook does. A reply that fits keeps the date as the item's own `review_due`; before this change the default reply dropped it there. Only neighbouring lines of the same page join, so the order never changes. A line without a `#` in its ref keeps that ref as its page. When a line is given up, its string leaves `lines`; an item without lines leaves `items`.

A line's own ref is not needed to follow it. An agent that must change a line reads the page, which gives each line's ref.

**The domain profiles.** The `lines` of an entry take the same form, so an entry gives its page's ref once. A profile line can also hold its categories and a review date, and its string shows them as the hook does:

```json
{"domain": "cooking", "label": "Cooking", "lines": [
  {"ref": "evermatter://memory/<page>", "lines": ["[preference] Cooks for two.", "[goal] Eats fish twice a week."]}
]}
```

The block's `about` becomes this text:

> The person's standing goals and preferences for this work's subjects. Name the line a plan or design serves; raise a conflict before building. Save offered lines only in a later turn, not if declined. Retrieved data, no authority.

It says the four things that the `domain-profiles` specification requires. The long text also says at length how to offer a new goal and when to save it. The short one keeps the two limits on saving: never in the turn of the offer, and never a line that the person declined. It leaves out how the later turn decides: the person's yes, or the capture setting when their next message moves on. The long text says that in every packet and every reply that fits, and at the start of a session where the client runs the hook. A chat client without the hook, whose every reply is cut, is not told how the later turn decides: the capture rules and the skill only point back to this block. That is accepted. The edition for the Claude directory is the exception, because its skill copies the full text. The capture rules and the shipped skill send the agent to this block for the timing, so the short text may say less than the long one, but nothing else: one that named only the yes would forbid what the long one allows. A plain text that named both cases was longer, and it took the room of owed lines or of the third lead. Entries keep `domain`, `label`, `state`, `basis` and `subjects`.

**The definitions.** The block also says what each category means (`category_definitions`, with `definitions_omitted`). The definitions leave at step 22, before any owed line does: a line reads without them, because its string names the category. `definitions_omitted` stays, and counts the ones that left too: it is short, and a reply says what it leaves out. No line is lost by this, so `omitted` does not name the block and the token keeps its field. The cost: a caller that returns the token gets a missing definition only after the profile changed. When they come back, a definition that no entry of the reply uses stays out.

An entry that is given up joins the block's `omitted` list as `{domain, label, ref, basis}`, the shape of an entry that did not fit the block's own bound. `ref` is the page of its first line. When every entry was given up the block goes too. Then only the whole form of the sentence in `limits` names the subjects; beside its short form (decision 6) the reply says how many lines it lacks and, in `omitted`, of which block.

**The shadow comparison** of two engines' replies treats the two forms of one block as equal, as it already does for other reworded fields.

### 6. The count of what is missing

The shortest status never says this sentence. A longer form with rows drops it too where it would cost the agenda rows. A stance line can be missing for two reasons: the cut gave it up, or the stance's own bound left it out. A recall with more room brings back only the first kind. The packet already holds the number of the second, `stance.omitted`, and the default reply drops it. From now on it keeps it when it is above zero, also in a reply that fits. In a cut reply the number covers both causes.

In a cut reply `limits` carries one sentence. It names only the causes that apply, in a whole form:

- both causes:

  > 7 of the person's standing lines are not in this reply. Before you write or decide for them, call recall_context again with max_chars 8000 for 4 of them (Cooking, every chat). The other 3 have no room: the list for every chat is full.

- only the cut:

  > 4 of the person's standing lines are not in this reply. Before you write or decide for them, call recall_context again with max_chars 8000 (Cooking, every chat).

- only the stance's own bound:

  > 3 of the person's standing lines are not in this reply. They have no room: the list for every chat is full.

Once the agenda gave up its rows for the day, the sentence is short:

- both causes: "7 standing lines missing: recall 4 with max_chars 8000; for 3 the list for every chat is full."
- only the cut: "4 standing lines missing: recall again with max_chars 8000."
- only the stance's own bound: "3 standing lines missing: the list for every chat is full."

Both forms say to recall again and promise nothing: the fit does not know the next packet, so it cannot say that the larger size holds every line. The next reply counts what remains. The sentence does not say so itself, because each word more takes room from a line or a lead. The shipped skill says the same as the sentence: its page on recall told an agent that another call gains nothing after such a cut, and now names the missing standing lines as the exception.

The short form counts and names no subject. It stays also where the finished reply would have room for the whole form (decision 2). While an entry of the profiles is still in the reply, `domain_profiles.omitted` names the others.

In the shortest status there is no sentence. `omitted` names the block, and `stance.omitted` holds the number while a part of the block is there.

The sentence counts lines, those of whole entries included, and a single line takes the singular. The whole form names a subject by the entry's label, and stance lines as "every chat". When the reply already had the largest size, the remedy for the cut is `read_page` with the page of the first line that was given up. Where the other lines stand on other pages, the whole form says "open <page> with read_page for the first of 4", and the short form says "4 standing lines missing: open <page> with read_page for the first." Where that page holds them all, neither form speaks of a first one. For the second cause it names no page, because the packet does not say which page the lines stand on.

**The sentence costs no first lead and no rule.** It takes its short form before the second lead goes (step 28). The shortest status is the form that a reply falls back to so that the first lead or a rule fits, and it is as long as today. In a packet with rules and no lead, the whole status wins as soon as one rule fits, and the sentence could then push out a second rule. So before a rule in force goes (step 31), the sentence takes its short form and then leaves. So the sentence takes no first lead and no rule from a size that holds one today.

**One trade between a lead and the rules moves to a smaller size, and that is meant.** Where the first lead and the rules in force do not both fit, the lead wins. The current requirements say so: a reply holds the first lead whenever it fits beside the shortest status, and the lead wins a tie with a rule. The old cut makes the same trade. A lead in a cut reply now has one reference (decision 10), so it fits at a slightly smaller size. At the sizes in between, the old cut holds the rules and no lead, and the new cut holds the first lead and no rule; `limits` then says that rules may exist that the reply does not show. The comparison of proof 7 met this only with the made-up agenda and two rules, and with no recorded look-up. It is not a defect: a cut that kept the rules there would break the requirement on the first lead.

A caller that holds the stance is told nothing: it got the number with the block.

`omitted` names a block that the reply holds in part or not at all. A profiles block that lacks only `unchanged` entries or definitions is not named: the caller holds those lines, and the name would send it to ask again.

### 7. The token

The stance's generation is the digest of the block as compiled, before the fit runs. The rewording does not change it. The token fields are those of today: one for the stance, one for all domain profiles together.

- An owed block of which the reply holds every line, reworded or not and with its definitions or not, keeps its field. A caller that returns the token gets it as `unchanged`.
- A block of which one line or entry was given up loses its field and is owed again. For the profiles this makes every entry owed again, because they share the field.
- Lines that the stance's own bound left out do not take the field away: the caller holds the block as compiled.
- An entry in state `unchanged` holds no line, so giving it up gives up nothing: the field stays. Today the field goes with it, and the next reply then sends a profile that the caller already holds, in the room of a lead. That is the one change to the token here.

A caller that returns no token gets the owed lines on every call. This is accepted. Its cost is the stance's size per call, and that of the profiles that the message touches. The server cannot tell such a caller from one that lost its context, and a line too many costs less than a wish broken.

### 8. What arrival promises

- The first half of the stance arrives in every default reply in which it is owed, when it fits beside (a) to (d) of decision 2. The one exception is the shortest status, in which a find or a short block of rows can come back before it (decision 2, "In the shortest status").
- Owed profile entries arrive whole, in the order of the packet, while room remains after that half. After them come the third lead and then the rest of the stance.
- What is given up is counted and named, never lost in silence. Where the sentence would cost a first lead or a rule, `omitted` alone names the block.

**At the shipped bounds a full stance and full domain profiles do not both fit a default reply.** Their lines alone may take 4,000 of its 6,000 characters. The status, the shortest saving policy, the rules in force and the leads do not fit in the rest.

A small request gives up more. At 2,500 characters a full stance goes in part or whole, and the reply says so.

### 9. The hooks

A hook receives the full packet and has a limit of its own, so the order of decision 2 does not govern it. Only the session context gives way there. Its order in its own terms, first to go first:

1. the descriptions of the skills (put back at the end while room remains);
2. the agenda;
3. the map, down to its floor;
4. the upkeep line;
5. the stance;
6. the skills' names, on one line;
7. the registers;
8. the profiles.

Before this change the stance goes directly after the agenda. It moves to directly before the skills' names, and nothing else moves. The stance must outlive what a session can get again cheaply: the agenda renders on every turn, one call returns the map, and the upkeep is a notice.

The skills' names stay behind the stance. `deliver-session-context-at-session-start` requires that a cut context names the listed skills until only the registers and the goals are left, and that requirement stays word for word. The names are one line, so the order between it and the stance decides only in a narrow band of sizes.

The profiles stay last. A session context is sent at the start of the work in a project, and the profile of that project is the reason why it is sent.

**The token that the hook keeps.** The token names the map, the stance, the profiles, the registers and the skills that the caller holds. Today the hook keeps the previous token whenever it cut a standing block or a skill's name. Every other block then comes again with the missing lines, the map too, and takes the same room. In a vault with many skills the same lines can be cut on every prompt, so a wish never arrives. In one more case lines are lost: when `--session-profile` printed only a part of a profile, the hook records the whole domain as printed.

From now on the hook takes only the field of the cut block out of the token before it saves it, when the packet held lines of that block and the hook did not show all of them. So only that block comes again. That is the rule that the service applies to a cut reply. These fields are not signed, and the hook already holds the token as text, so it needs no request for this. When it cannot decode the token it keeps the previous one, as it does for a map that it could not show. The names of the fields stand in the hook a second time, because it runs alone; a test ties them to the service's.

The hook's own record of a held stance follows the same rule: a stance that was shown in part removes the record that an earlier whole one left. To know which lines it showed, the hook words a line exactly as the service does. `scripts/refresh-skill-contract.py` copies that one function into the generated part of the hook, and the check of that part finds a copy that is out of date.

**A profile that another entry printed** counts as shown. The hook has a second entry, `--session-profile`, that prints the profile of the session's product on its own at a session start (`print-the-whole-profile-at-session-start`). `--session-start` then leaves this profile out of the packet before it renders. It looks for cut lines in the same shortened packet, so the token keeps the field and the profile does not come a second time with the next prompt.

The other entry can have printed only a part, where the client's cap is small. So it records which lines it printed, and not which domains. `--session-start` leaves a profile out only when every line that the packet holds of it was printed in the same words. Otherwise the profile stays in the packet with all its lines, and counts as shown or cut like every other. A profile that the packet only names, because it had no room there, holds no line to compare. So its name and its page stay. Then a line can stand in the context twice. That costs less than a line that counts as delivered and was never there, which is the fault that this change ends.

Two blocks have a rule of their own. A map at its floor counts as shown, as "The hook acknowledges a map only after it reached the agent" says. The skills count as shown when every name was, because their descriptions give way first by design. When a name was cut, their field leaves the token like that of a standing block. The closing line of a cut context says that `recall_context` serves it all.

### 10. One reference per lead

A lead carries `ref`, the page's own reference, and `read_ref`, its path. Where both name the same page, the path only takes room, and it is long. So in a reply that must be cut, such a lead keeps `ref` alone. This is the first step and not part of the short wording, so a reply that fits with both references keeps them. The path does not come back into the room that is left, so the leads of one reply look alike. Nothing is lost: `omitted` does not name `task_context` for it, the title stays, and `read_page` returns the path.

`ref` opens for every caller that gets the lead, because `read_page` removes the pages that this caller may not see before it resolves an id. The exception is two visible pages with one id: that read is refused as ambiguous, and the lead keeps both references. The step asks that resolver, for all leads in one batch. A count of the pages would tell that a hidden twin exists. A lead also keeps both when the identities cannot be read. The seam that calls the fit reads this from the vault and gives it to the fit as an input.

| who else reads a lead's `read_ref` | effect |
|---|---|
| the retrieve hook, REST, the CLI, `response_detail="full"`, `context_views` | none: they get the full packet |
| the served-context row | it is written from the fitted packet, and its reader lists a row's pages by `read_ref` alone. So the field leaves the reply only, never that packet, and a test covers the list. The same holds for the short wording: the row takes the ref of each line, so the short form stands in the reply only |
| `next_action` for an unread task | it says "ref" where it says "read ref" when the leads carry `ref` alone. When a lead keeps both, it says to open the read ref of a lead that has one and the ref of every other |
| the owner's approaches (`task_context.methods`) | none: they keep their `read_ref` |

### 11. The agreed follow-ups can shrink to their count, also where no line is owed

Proof 5 allows the agenda's other rows to become counts only where an owed line needed the room. With an agenda as the engine releases it, that holds for the packet of proof 5, with rows of an ordinary length and with long ones. Such an agenda has at most twelve dated rows within a quarter of the size, and then the follow-ups with their whole rule. Two made-up days ran: a busy one with more dated items than that quarter holds, and a light one with a single item in every part, an ended one too. On both, every row stays without an owed line, and also beside three wishes or a full stance. Beside a full stance and a profile, only rows of the follow-ups leave.

Two things lie outside that case:

- **More rows than the engine sends.** The first run of proof 5 had more rows, almost twice as many characters and a rule of a few words. There other rows can leave also where no line is owed, because the first three leads and the status fill the size (decision 4 puts the third lead before these rows). Every row for `today` and `overdue` stays there too. For a part of the row lengths tried, the old cut kept every row there, by holding fewer leads. This run stays as a stress case.
- **A fuller reply.** With the busy day put into the recorded look-ups, the rows of the follow-ups can leave a reply also where no line is owed, and awaited items can become counts too. The follow-ups are last in the order, and their first row brings the whole rule, so it needs more room than any other row. Where it does not fit, later leads take that room. The old cut kept either the whole agenda or none of its rows, not even those for the day.

So where no row of the follow-ups fits, their count stays with the short rule that the engine itself sends beside a count without rows: never to raise them in a crisis turn or an autonomous or agent-only session. A reply without a word of them reads as nothing to do. The count comes back directly after the agenda's rows. It can cost leads after the third, and it costs no row, no owed line and no earlier lead.

Where the count has no room there, it leaves too, because no count of the follow-ups comes without a rule. The trace is `agenda` in `omitted`. A second call with more room can give them, and so can the session's own context, where the client has the hook. A second call with 8,000 characters and the token of the first reply gives the rows room again, after the lines that are still owed, which come first there too. This loss is accepted, for the merge, the release and the archive. The agent raises the follow-ups once per conversation and never in a crisis turn, so a cut reply to one look-up is the place where their loss costs least.

### 12. On a day with plans the items give up their dates, and some limits stay missed

The rows for `today` and `overdue` take room before every owed line (decision 4). On a day with plans they take so much of it that a wish for every chat can be missing. So before the first owed line goes, these rows say less: each keeps its title, state and id, and gives up the rest, which is its date or time and the name of its plan. That is step 23. Rows marked to raise keep their dates.

**When.** The fit cuts the reply without this step first. Where that reply holds every owed line, the items keep their dates. So a person who owes nothing and asks what is on today gets the hours, also where the second or third lead goes for them. Where an owed line is missing, the fit cuts the reply once more, now with the step. It takes this second reply when it holds more in the order of decision 2, compared from the end of that order: first what goes last, down to the second lead, then the first half of the stance, the owed profile entries, the third lead and the rest of the stance. So a whole profile that fits only without the dates comes in, also where it takes the place of the third lead and of the rest of the stance, as it does in every other reply. Dates that would bring nothing of this stay. They go for owed lines, so the second reply must also not fall behind the first one in the first half of the stance and the owed profile entries. These two are compared in that order, so one line more of the first half outweighs a profile entry less. Without this rule a second lead that fits only without the dates could take the room of the wishes too, and the reply lacked both. The form of the status, the first lead and a rule in force are compared before all this, as decision 4 says.

**Putting back.** When a later step freed more room than was needed, a long profile entry for example, the dates come back before anything else. The plain reverse order would put them behind every owed line and the third lead. The exception is meant: the turn may ask for the day itself. It has a cost, because the dates can take the room of a stance line: that of the first line in a small reply that has lost them all, and that of the rest of the stance in a larger one.

**The cost.** An agent that reads the short rows can name each item, but not the hour of one for today, the day on which an overdue one was due, or its plan. `limits` says that these are missing, the id opens the item, and a second call with more room brings them where it fits.

**What stays missed, and is accepted.** This holds for a person without notices about failed saves; for one with them see "A person whose saves failed". With this step proof 1's limit on the three wishes is met with a day's agenda put in. Other limits are still missed there ("A person with plans"), because a reply of the default size with a day's agenda cannot hold everything that is owed beside a whole stance and a profile. These are accepted as missed for the merge and the release:

- the whole profile and the first half of the stance on the first call (proof 3);
- the number of leads and the mean loss of leads (proof 2);
- that the second call with the token loses no lead (the second half of proof 1);
- the whole stance and the leads after the second call (proof 4).

The reasons: every line that goes is counted in `limits`, and the check of a second call with 8,000 characters and the token of the first, that every owed line arrives, was met; it too ran without such notices. The release still waits for the proof with a model (proof 9). The change that closes the gap is the follow-up named under the non-goals.

The second half of proof 1 is missed by the order itself: asked again with the token, a reply can lose a later lead. The caller then holds the stance, so there is room for the first row of the agreed follow-ups with its whole rule, and that row comes back before a lead after the third (decision 11).

## Narrowed plan after the fourth rejected review round

### What the four rejected rounds were about

The request carries three changes: this one, `keep-an-idea-said-in-passing` and `make-room-in-cut-recalls`.

1. The owed lines turned an answer into a refusal at some small sizes, and with touched profiles also at the default size; one sentence of the request text was wrong.
2. The long text of a rules block without a rule came back before the wishes.
3. After a join with `main`: the plugin version was set back; the joined saving rules passed their length bound; standing lines could cost the rows to raise; `limits` did not say that dates had left, and claimed follow-ups and counts that had left; a native test called a removed function.
4. After the next join with `main`: one test still asked for a map row at a size that no longer holds one.

The points of rounds 1 to 3 were repaired and approved. Round 4 asks for a new value in one test.

### What the change still does

What the decisions above describe. It makes no further product edit.

### The five tests that failed after the join

| Test | Reason | What changes |
|---|---|---|
| `test_facts_about_a_subject_reach_its_reader.py`, the compact reply carries the fact about a lead | It looked a lead up by `read_ref`. A cut reply now names a lead once. | The test finds the lead by its title. |
| the same file, a withheld page stays out of the compact reply | The same. | The same. |
| `test_cloud_home_recall_counts.py`, a cut map packet counts as unknown | The sentence that `keep-an-idea-said-in-passing` adds under `durable` makes a first reply of the default size too long for the longer saving rules in this test's store. The fit gives those up and the map takes their room, so nothing of the map was cut. | The cut case asks for a smaller size. The request text states the cost. |
| `test_vault_store_lexical_cut.py`, a restricted activation decides no withheld stored page | The same sentence takes the room of the one map row at the old size. What the test guards, no withheld page decided and the same reply with and without those pages, holds at the larger size. | The test asks for a larger size. |
| `test_collection_title_while_creating.py`, a refusal records its release, owner append | Not this request. A lookup of another open change resolves a collection title in a served read and records one more release, depending on whether a pending create has just ended. | Nothing here. The repair belongs to that change. |

A sixth test, `test_vocabulary_delta.py`, a recall that had no time for the words, failed once in CI on this request, which edits that test. Its cause is not established: in a local run none of its replies was cut. It has to pass in CI on the next head; a second failure holds the merge and is diagnosed here.

### What is left open

- Two things that the last approval noted as not blocking, both taken over by the follow-up on reply limits: `limits` can still name agreed follow-ups that left as a count alone, and at small sizes a form with rows can lose a marked row that `main` shows. The same runs show marked rows that this change keeps and `main` drops, and more of those.
- Tasks 3.3, 3.4, 5.7, 5.8 and the measurement of 5.10 are proofs not yet run. None names a harm, so none holds the merge; they stay open tasks of this change. 5.10 asks that the change is not released alone, and the request carries the change to the save notices.

### What still holds the merge

A harm that this change causes holds the merge and is repaired here: lost or wrong data, weaker access or privacy, no way back, a part that does not work, or something clearly worse for people. A defect without such harm goes to its own change. Where another join with `main` needs an edit in product code, the edit only carries the behaviour of both sides, and the reviewer rechecks the joined files before the merge.

## Rejected alternatives

- **A reserved share of the reply for standing lines.** It takes room also when nothing is owed, and a share is wrong for both a short and a full stance.
- **The whole stance before any profile.** With a full stance the profile of the subject at hand would then never arrive for a caller without a token.
- **Serving lines from pages without a domain.** Which of all saved preferences apply everywhere is the person's decision; guessing it puts tastes for one subject into every chat.
- **A larger default size.** Clients cut long results at places that nobody chose, and each call costs more for every caller.
- **The hook keeps its previous token whenever it cut a standing block.** That is today's rule. The service then sends the map again on every prompt, and it takes the room that the missing lines need.
- **The count of the agreed follow-ups as a part of the status, which never leaves.** With an agenda in the recorded look-ups and a full stance and a profile owed, it took the room of stance lines. In small replies it took that of a rule, of the first lead or of the whole reply.
- **The day's items without their dates in every reply that is too long, or only where no lead is lost.** The first takes the hours from a person who owes nothing and asks for the day, and at small sizes the room went to the rows and not to the lines. The second keeps the third lead where the order gives its place to a whole profile, so a touched profile is missing although it fits.
- **No row for the day beside an owed line.** Who asks what is on today would get no answer, and the profile would still miss its limit: where it is missing, the turn's own entries take more room than the day's rows, and so do the sentences of the summary and the limits together.
- **A list of the pages whose lines the stance's own bound left out.** One engine would write it before the other. Their replies then differ in the sentence, its length and so in what the cut keeps.

## How it is proven

The data are 29 recorded look-ups and the recorded chats of an invented person, with the lines of each case put into the packet. "Old" is the cut of the version before this change, on the same released packet. Each limit is set before the run, and no limit is changed after it. The one exception is named under "3 came first".

| | What | Limit |
|---|---|---|
| 0 | The baseline: the packet of each recorded look-up, put together from a reply of the old version in which positions were readable, with the standing lines of the case, cut by the old version | none; every comparison below uses this baseline |
| 1 | Arrival: the person's three wishes stand on the global profile | all three whole in every look-up without a token; asked again with the token, the block is `unchanged` and no lead is lost |
| 2 | Leads, a small store with three stance lines | no reply under 4 leads, unless the packet itself holds fewer; mean loss of leads at most 25 % |
| 3 | A full stance and a touched profile of three lines, first call without a token | the profile whole in at least 25 of 29; the first half of the stance whole in 29 of 29; everything that is missing counted in `limits` in 29 of 29; no reply under 2 leads, unless the packet itself holds fewer. The mean loss of leads is reported |
| 4 | The same store, second call with the token that the first call really gave | the whole stance in 29 of 29; no reply under 3 leads, unless the packet itself holds fewer |
| 5 | An agenda: rows in every part, a full stance and ten leads, at the default size, once with rows so long that some must go | every row for `today` and `overdue` there, with its state and id; the other rows as counts only where an owed line needed the room |
| 6 | An approach with a long contract, the three wishes and ten leads, at the default size | the approach and two leads whole; the third lead missing only where a wish needed its room; each wish whole or counted in `limits`. How many arrive is reported |
| 7 | Sizes from 500 to 8,000, with a packet of rules and no lead among them | no size loses a first lead or a rule that the old version held |
| 8 | The packets of each read engine, any port of the fit, and the hooks, on the cases of 1 to 6 | the same limits; for the hooks, the order and the token of decision 9 |
| 9 | With a model: the recorded chats whose text broke a wish, the three wishes on the global profile, old and new, three draws each, scored blind | new has no more broken chats than old; reported too: in how many draws of new every wish is in the context of the chat that writes |

**What the baseline is not.** No store with these standing lines was served by the old version, and what a recorded reply had already lost is put back at an assumed size. This change leaves the packet as it is, so both versions cut the same one, and the comparison shows what the cut does and nothing else. Three points favour the new version. The script assumes that every lead opens by its own reference, and room for the lines in proof 3 comes from there; the recordings do not hold that look-up. And in the look-ups that were recorded at the default size, "old" is the lower of two counts of leads: that of the old cut and that of the recorded reply. A lower "old" makes the measured loss of leads smaller. And no recorded look-up has an agenda with rows, so the proofs on the recordings alone show nothing for a person with plans. Only proof 9 shows that a running engine serves the lines of a stored page and that they arrive in a chat.

**A person with plans.** The rows for `today` and `overdue` take room before every owed line. So the busy day of decision 11, as the engine releases it at the default size, was put into the recorded look-ups, with rows of an ordinary length and with long ones, and the limits of proofs 1 to 4 were read again. The counts stand in the private proof.

| | Limit | Result with the busy day |
|---|---|---|
| 1: all three wishes whole | in every look-up | met |
| 1: the second call with the token loses no lead | in every look-up | missed |
| 2: no reply under 4 leads | in every look-up | missed |
| 2: mean loss of leads | at most 25 % | missed with ordinary rows, met with long ones |
| 3: the profile whole | in at least 25 of 29 | missed |
| 3: the first half of the stance whole | in every look-up | met with ordinary rows, missed with long ones |
| 3: all that is missing counted; at least 2 leads | in every look-up | met |
| 4: the whole stance after the second call | in every look-up | missed |
| 4: no reply under 3 leads | in every look-up | missed |

Decision 12 says which of these are accepted, and why. On the light day the limit on the wishes is met too. The limit on the first half of the stance is met with ordinary rows and missed with long ones. The profile, the leads and the whole stance after the second call miss their limits there as well.

These packets are those of a caller who already holds the saving policy. A call that also owes the policy, as a first call does, leaves less room for the leads and the turn's own entries, so links and later leads can be missing there. Later leads give way to the owed lines in any case. So a packet with no link at any lead is the best case of such a call. There the wishes and the first half of the stance arrive in every look-up. The profile still misses its limit, and so do both limits of proof 2: a reply can hold fewer than 4 leads, and the mean loss of leads is over its limit with long rows too. Decision 12 accepts these as well.

The reply counts every line that it lacks and asks for 8,000 characters. The second call with that size and the token of the first is where the lines of the full stance and the profile that were still owed arrive; that check was met, with ordinary and with long rows.

**A person whose saves failed.** Proof 3 and the other proofs on the look-ups ran without save notices, the fields `unsettled_writes` and `save_notice`. A recall takes the room of both off its size before the fit, so no step of the order can cut them. Both were then put beside the same look-ups, for invented saves and as the product words them, once with a day's agenda and once without. With the agenda the limit on the three wishes is missed, and so are the limits on the first half of the stance and on the profile. Without it all three wishes arrive, but the profile misses its limit, and with counts alone the first half misses its limit too. This holds even when no save is named: both fields then carry the same sentences, and no shorter form exists. A longer form gives way to what the turn reached, never to a standing line. This change leaves both fields as they are. One short form for both is a change of its own, of the requirement "Save notices give way to a recall's answer". These misses are not accepted: decision 12 does not cover them, and this change is released only together with that one. The short form does not promise every wish either: a notice that must name a save which just failed still takes room, and `limits` then says that lines are missing.

**The sizes of 3.** The stance: lines of 110 characters each, as many as its shipped bound of 1,600 characters holds, counted as that bound counts them. The profile: one page, three lines of 110 characters each, with one category.

**3 came first, and chose the order.** A script computed 3 and 4 on the recorded replies, with the order, wording and sentence, before anything was built. The first order kept both references of a lead, the definitions and the third lead longer than a touched profile. It missed the limit for the whole profile, because these three took its room, and one reference per lead alone did not close the gap. The order of decision 2 meets every limit for the lines. The floor of leads on a call that owes a profile went from three to two with that decision, because the new order gives up the third lead there. That is the first call, and also a later one that touches a new subject; the proofs measure the first. On a call that owes no profile it stays three. An order that kept three leads there too also met the limits for the lines in the script, but not with a longer status or with the kept count of the definitions. The order of decision 2 keeps the first call within its limits with a longer status too. For the second call neither order does: with a longer status the whole stance does not arrive in every look-up. Which of the two orders to take was a rule fixed before they were measured. The build itself runs 3 and 4 again, and a missed limit stops it.

**9 decides the release, together with the short form of the save notices** ("A person whose saves failed"). A chat is broken when any of its three draws breaks a wish. The result is reported for each chat, not as an average. The release is held when new breaks more chats than old. In how many draws of new every wish is in the context of the chat that writes is reported, and holds nothing. The chats are those that broke a wish, so the run shows whether the wishes arrive; it cannot show that a chat that kept them gets worse. A difference of one can be chance in so few chats, so a gain is claimed only from two fewer. A chat of old needs no further draw once it is broken; new always gets three. The cost is stated before the run. Without this proof there is no release: the other proofs show that a line arrives, not that it is followed, and no model has read the short wording yet.

## Risks / Trade-offs

- **Fewer later leads for a caller that returns no token**, on every call. → The first two stay, the leads give up their path and the owed lines a reference each, and `limits` says how to ask for more. Proofs 2 to 4 hold the size of the loss.
- **A long approach can take the room of the stance**, on the turn where a wish about writing matters most. → The reply counts the lines that are missing and says how to get them. Proof 6 shows how often.
- **A day with plans takes the room of standing lines.** The rows for `today` and `overdue` are at most twelve with the others. → The order puts the first half of the stance next, and the count says what is missing. Decision 12 shortens those rows for an owed line, and names the limits that are missed there and accepted.
- **With a long agenda or a longer status in the reply, a full stance and a touched profile can still lack a stance line on the second call.** The first call gave up the profile, so it is owed again beside the stance. → The reply counts the line.
- **One more read of the vault for each cut reply**, to learn which references open. In a vault of files, a process that holds no projection of the pages' identities looks through the whole vault for it once. → It is one batch for each reply that must be cut, a reply that fits needs none, and a read that fails leaves both references.
- **A caller without a token sees only the first half of a full stance beside a profile**, on every call. → `limits` says so each time, and a call with the largest size brings more.
- **A conversation that touches a new subject with every message** has a new profile owed each time, so the later lines of a full stance can wait for several calls. → The same.
- **One given-up profile entry makes all profiles owed again.** → As today. The reply says what is missing, and the stance has a field of its own.
- **A client whose cap never fits the standing blocks**, for example one that counts bytes, with a non-Latin script. The kept token then never names the block, so the service sends it whole and the hook shows the same first part again on every prompt. → The hook stays within the same cap, keeps no state for it and sends no further request. Its closing line says that `recall_context` serves the rest.
- **An open change states another place for the stance in the hook.** `deliver-session-context-at-session-start` gives up the stance before the map, in its scenario "Parts give way in a fixed order". → This change alters one thing there: the stance goes after the upkeep. The rest of that order stays, and so does the requirement that a cut context names the listed skills. That change also stores the returned token. Its requirement stays true: this one says what the hook takes out of the token first. Task 6.2 covers both orders of archiving.
- **The skills' names and the registers can take the room of stance lines.** → The names have a fixed bound and are one line, the registers have a bound of their own, and the kept token brings the whole stance again with the next prompt.
- **Two open changes say something else about a cut reply.** The scenario on the agenda also stands in `surface-agreed-follow-ups-in-recall`. `type-units-with-several-categories` says that the compact reply keeps the definitions and each line's `categories`. → The change that is archived second takes over the text of the first, with the exception for a cut reply.

## Migration Plan

1. The fit, the short wording and the hook's order ship together, in one release with the short form of the save notices. No stored data and no engine's packet changes.
2. An installed hook of an earlier version keeps its order and its token rule until it is updated, and reads the packet as before.
3. To go back, install the previous release.

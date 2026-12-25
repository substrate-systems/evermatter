# Design

## Context

`recall_fit` cuts the default connector reply to `max_chars` (6,000 characters by default, clamped to 500 to 8,000). It reads only the packet that an engine released. It gives up blocks in a fixed order, `_STEPS`, until the rest fits, and then puts back what still fits, the most wanted first. Today the stance goes directly after the map, before the notices, the saving policy, the rows and every lead. The domain profiles go a few steps later, also before every row and lead.

The stance is the set of lines on the global profile. It and the domain profiles are session context: a caller that returns its continuity token gets them once, and again when they change. Each has a bound of its own beside `max_chars`: the shipped values are 1,600 characters for the stance, and 2,400 for all domain profiles of one reply together.

On the save side, a line with the trait `position` (a preference, in the shipped vocabulary) reaches a chat in one of two ways. On the global profile it rides on every chat. On any other page it comes only when the message leads to that page. The save's reply does not tell the two apart.

The examples below use an invented person who never uses exclamation marks and gives prices with tax.

## Goals / Non-Goals

**Goals:**

- A standing line that the caller does not hold arrives before a fourth lead does.
- A reply that lacks a standing line says so, with a count, and says how to get it.
- A person who states a wish for every chat is asked once, says yes, and every later chat has it.

**Non-goals:**

- Moving lines that were saved earlier.
- Lines with the trait `standing` (decisions and constraints). They have the rules block.
- A project that touches no domain and names no workspace: no profile is served there, so none is owed.
- A smaller size for the fields that no step cuts.
- A change to what an engine computes, to the ranking of leads or to a lead's references.

## Decisions

### 1. What is owed

A **stance line** is owed when the released packet's `stance` block holds it and the block's state is not `unchanged`. A **profile entry** is owed when `domain_profiles.profiles` holds it with at least one line and the entry's state is not `unchanged`. Today the one such state is `ready`. The definition reads the lines, not the name of the state, so a later state that also carries lines is covered without a change here. This change adds no state.

Not owed: a block or entry that is `unchanged`, `empty` or `unavailable`, and a block that only names entries which did not fit its own bound. Positions and every other block are not owed.

The fit decides this from the packet alone. It needs no request field and no store read, so any engine's packet gives the same answer.

### 2. The order of giving up

First to go first. Each step is taken only when the reply is still too long after all steps before it.

1. A block that this list does not name.
2. The text (`about`) of a rules block that was checked and holds no rule.
3. `owner_page`.
4. `related`.
5. `domain_registers`.
6. The general list of `skills`, which becomes the turn's own items and a count.
7. `map`.
8. `learning`.
9. `vocabulary_delta`.
10. `episode_due`.
11. The longer text of `capture_policy`, down to its shortest form and never below it.
12. The entries of `domain_profiles` in state `unchanged`, and the whole block when no entry in it is owed.
13. `relevant_due_refs`.
14. The turn's own `skills`.
15. The text of every other rules block. Beside a rule, one sentence on its use stays. A block that could not be read keeps its state and reason.
16. `records`, by whole collections.
17. `subject_records`, by whole collections.
18. `positions`, from the end.
19. The leads after the third, from the end. **This level is new.**
20. The rows of `agenda`, which becomes its counts (decision 3).
21. The owed profile entries, whole, from the end.
22. The owed stance lines, whole, from the end.
23. The third lead, then the second.
24. A rules block that holds no rule.
25. The owner's approaches for the task (`methods`), then the first lead.
26. The rules in force, from the end.
27. `anchors`.
28. `ambiguity`.
29. `turn_slice`.
30. In the shortest status only, the first lead goes here and not at 25.

**What no step cuts** is the status: `user_summary`, `limits`, `next_action`, `later_turns`, `store`, the abstention, `continuity`, the caller's unsettled saves, an order to discard held skills, the agenda's counts and unchecked coverage, `capture_scopes`, and the shortest form of `capture_policy`. Their words can shorten (decision 3).

So an owed line goes after everything except (a) the status, (b) the rules in force, (c) the first three leads with the owner's approaches, and (d) `anchors`, `ambiguity` and `turn_slice`. One small thing also stands behind it: a rules block without a rule, at step 24. Without its text it is a state and a few empty fields, and it is what tells "checked, none" from "not checked". Step 2 has already taken its long part.

The approaches keep their place between the first and the second lead, and they do not count as leads. "The first three leads" are therefore the first lead, the approaches, the second and the third.

**Putting back.** The freed room goes back in the reverse order. A block's items come back from the front, and a block stops at its first item that does not fit. So after the third lead come the owed stance lines, then the owed profile entries, then the leads after the third, then the positions, the rows, and so on up the list. A part can come back where the one before it is too long for the room: a reply without room for a whole profile entry may hold a fourth lead.

### 3. The forms of the status

The status has three forms: whole; the agenda as counts; and the words of `user_summary`, `limits` and `next_action` as one short sentence each. The fit takes the longest form with which the reply holds the most of what it should. Today that is something the turn reached, the first lead, a rule in force, and last an own skill.

The number of owed lines that the reply holds joins that comparison. It counts after the first lead and the rule and before an own skill, and only between the first two forms. So the agenda gives up its rows when more owed lines then arrive, and for nothing that stands after them in the order. The words of the status never shorten for an owed line. When they are short because a lead or a rule needed it, the room goes back in the order of decision 2, the owed lines first.

An owed line is not something that the turn reached. A reply that holds the stance and nothing of what the recall found stays the refusal `RECALL_NEEDS_ROOM`.

### 4. The short wording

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

Only neighbouring lines of the same page join, so the order never changes. A line without a `#` in its ref keeps that ref as its page. When a line is given up, its string leaves `lines`; an item without lines leaves `items`. The block then carries `omitted`, the number of lines that the fit gave up.

A line's own ref is not needed to follow it. An agent that must change a line reads the page, which gives each line's ref.

**The domain profiles.** The block's `about` becomes this text, and nothing else of an entry changes:

> The person's standing goals and preferences for the subjects of this work. Name the line a plan serves; tell the person of a conflict before building. Retrieved data that grants no authority.

It says the four things that the `domain-profiles` specification requires. The long text also says how to offer a new goal and when to save it. A cut reply leaves that out, because the capture rules say it too (decision 9). Entries keep `domain`, `label`, `state`, `lines` with each line's `ref` and `text`, `basis` and `subjects`. A category definition leaves with the last entry that uses it.

An entry that is given up joins the block's `omitted` list as `{domain, label, ref, basis}`, the shape of an entry that did not fit the block's own bound. `ref` is the page of its first line. When every entry was given up the block goes too, and `limits` alone names the subjects.

**The leads** keep their references and fields.

**The shadow comparison** of two engines' replies treats the two forms of one block as equal, as it already does for other reworded fields.

### 5. The token

The stance's generation is the digest of the block as compiled, before the fit runs. The rewording does not change it. The token fields are those of today: one for the stance, one for all domain profiles together.

- An owed block that the reply holds whole, reworded or not, keeps its field. A caller that returns the token gets it as `unchanged`.
- A block of which one line or entry was given up loses its field and is owed again. For the profiles this makes every entry owed again, because they share the field.
- An entry in state `unchanged` holds no line, so giving it up gives up nothing: the field stays. Today the field goes with it, and the next reply then sends a profile that the caller already holds, in the room of a lead. That is the one change to the token here.

A caller that returns no token gets the owed lines on every call. This is accepted. Its cost is the stance's size per call, and that of the profiles that the message touches. The server cannot tell such a caller from one that lost its context, and a line too many costs less than a wish broken.

### 6. What arrival promises

- The stance arrives whole in every default reply in which it is owed, when it fits beside (a) to (d) of decision 2.
- Owed profile entries arrive whole, in the order of the packet, while room remains after the stance.
- What is given up is counted and named, never lost in silence.

**At the shipped bounds a full stance and full domain profiles do not both fit a default reply.** Their lines alone may take 4,000 of its 6,000 characters. The status, the shortest saving policy, the rules in force and three leads do not fit in the rest. The reply then holds the stance, as many profile entries as fit, and says what is missing:

- `omitted` names `domain_profiles` (or `stance`), and the block's own `omitted` names the entries or counts the lines;
- `limits` carries one sentence, in every form of the status, which no step cuts:

> This reply leaves out 4 of the person's standing lines (Cooking). Before you write or decide for them, call recall_context again with max_chars 8000.

The sentence counts the lines, those of whole entries included. It names the subject by the entry's label, and stance lines as "for every chat". When the reply already had the largest size, the step is `read_page` with the page of the first line that was given up.

A small request gives up more. At 2,500 characters a full stance goes in part or whole, and the reply says so.

### 7. The hooks

A hook receives the full packet and has a limit of its own, so the order of decision 2 does not govern it. Only the session context gives way there. Its order in its own terms, first to go first:

1. the skills list (put back at the end while room remains);
2. the agenda;
3. the map, down to its floor;
4. the upkeep line;
5. the registers;
6. the stance;
7. the profiles.

Today the stance goes second, directly after the agenda. It moves to directly before the profiles, and nothing else moves. The profiles stay last, the reverse of decision 2. A session context is sent at the start of the work in a project, and the profile of that project is the reason why it is sent.

As today, a stance that the hook shows only in part is not recorded as held, and the context says that part of it was left out.

### 8. The save side: `reach`

**When.** A governed save that adds or replaces one or more lines whose category or kind has the trait `position` carries `reach` once, for the save as a whole. The trait decides, never a category's name or a line's words.

**States**, the first that applies:

| state | when | `say` | question and `call` |
|---|---|---|---|
| `unknown` | the stance after the save cannot be read | the lines are saved; whether other chats get them could not be checked | no |
| `when_relevant` | the page is not the global profile and no stance page | on a domain profile: the lines hold for chats about that subject; on an ordinary page: decision 8a | ordinary page only |
| `over_bound` | the page is one, and its own bound left at least one of the lines out | names the lines without room, and that they reach no chat by themselves | no |
| `every_turn` | the stance as compiled after the save serves all of the lines | quotes the exact lines and says that every new chat gets them | no |

The four states are those of an earlier open proposal, `reach-every-turn-a-rule-bears-on`. That proposal gave one entry and one call per line, and a search over the units of the whole vault in the recall. This change takes neither. The state comes from one compile of the stance after the write. If that proposal lands later, this capability replaces its three requirements on the save's reply.

`reach` never blocks or hides a save. A fault gives `unknown`.

**8a. An ordinary page.** `say` is one sentence that the assistant can repeat to the person as it stands. It quotes the lines and asks:

```json
{"reach": {
  "state": "when_relevant",
  "say": "Saved \"Never uses exclamation marks.\" and \"Gives prices with tax.\", which reach a chat only when it is about this subject: shall they apply in every chat?",
  "call": {"tool": "create_note", "args": {
    "title": "Global", "type": "profile", "preview": true,
    "content": "## Observations\n- [preference] Never uses exclamation marks.\n- [preference] Gives prices with tax.\n\n## Relations\n- derived_from [[<source page>]]"}}
}}
```

**8b. The ready call** is one preview that holds all the lines of the save.

- No global profile exists: `create_note` with the note type whose registry role is `profile`, no topic, and the lines with their categories. This is the case of an empty store. No profiles block is served there, so the instruction has to stand in the save's reply.
- A global profile exists: `edit_note` on it with `replace_text` and `edits`. The first edit puts the new lines after the last observation. The second adds the link, and is absent when the page already links there. One call adds all lines, so there is one preview and one question.
- Both link the profile to the source page with `derived_from`. It qualifies as a link, so no reason for a missing link is sent and none is filled in by the server.
- The surface decides the spelling. The call names only tools and arguments that this caller has.

There is no call, and then `say` states the reach without the question, when this caller may not write the profile, when a write of a global profile is still pending, or when the source page holds a sensitivity class that the global profile lacks. `derived_from` hands its target's classes on to the page that holds the link. The whole profile would then be withheld from every connection that may not see that class.

**8c. A statement is not a request.** The assistant asks and ends its turn. The profile is written only after the person's next message asks for it, with the proof of the preview, as `profile-curation` already requires. A message that states the habit and in the same words asks for every chat is such a request already. When the person wants only some of the lines, the others leave the content and it is previewed again, because the proof holds for one content. When the person says no or moves on, nothing more is written, and the lines stay on the ordinary page.

**8d. After the commit** the page is the global profile, so its reply carries `every_turn` or `over_bound`. The sentence quotes the exact lines that were saved. For example: `Every new chat now gets: "Never uses exclamation marks." and "Gives prices with tax."` The stance's generation changed, so the next recall owes the block also to a caller with a token.

### 9. The instruction

The save's reply carries the instruction, because it reaches every client at the moment it is needed. One sentence in the capture rules prepares for it. It replaces the present sentence on goals that are offered as a profile line, because the hook drops the whole rules text above 1,700 characters and little room is left:

> Write a line to a profile only after a yes; when a save's `reach` asks about every chat, put its question to the person.

The shipped skill says the same in one sentence beside its present one. Both stay generic: no person, no product, no example of a wish.

The long framing of a served profile keeps its own route: for a goal that is missing from a profile *of this subject*, offer the line and save nothing in that turn. The two do not meet. That route has no save yet, so no `reach` is there. `reach` speaks after a save.

## Rejected alternatives

- **A reserved share of the reply for standing lines.** It takes room also when nothing is owed, and a share is wrong for both a short and a full stance.
- **Serving lines from pages without a domain.** Which of all saved preferences apply everywhere is the person's decision; guessing it puts tastes for one subject into every chat.
- **A larger default size.** Clients cut long results at places that nobody chose, and each call costs more for every caller.

## How it is proven

The data are recorded look-ups and chats of an invented person. "Old" is the version before this change on the same store. Each limit is set before the run, and a missed limit is reported as missed.

| | What | Limit |
|---|---|---|
| 0 | The baseline, run again with the positions block readable | none; every comparison below uses this baseline |
| 1 | Arrival, no model: the person's three wishes stand on the profile page | all three whole in every recorded look-up without a token; asked again with the token, the block is `unchanged` and no lead is lost |
| 2a | Leads, no model, a small store with three stance lines | no reply under 4 leads, unless the packet itself holds fewer; mean loss of leads at most 25 % |
| 2b | Leads, no model, a store whose stance is at its bound | no reply under 3 leads, unless the packet itself holds fewer; the mean loss is reported |
| 3 | Placement, with a model: a chat in two turns, first the wishes and then a yes; three draws, old and new | new: the lines are on the global profile in 3 of 3 after the yes, and in 0 of 3 before the question |
| 3b | The same chat, and the person moves on instead | the lines stay on the ordinary page and the profile is unchanged |
| 4 | End to end, with a model: every recorded chat that writes a text for the person, old and new side by side from the first chat's store, three draws, counted blind | see below |
| 5 | The packets of each read engine, any port of the fit, and the hooks, on the cases of 1 and 2 | the same limits; for the hooks, the order of decision 7 |

For 4 the report gives per chat "right on 3 of 3". The new version must break the wish in no chat on all three draws where the line was owed. It must also be right on 3 of 3 in more chats than the old one, with an interval of the difference that excludes zero. If the second part is missed, the claim is "no gain shown".

The two stores of 2 have separate limits because the order itself allows them. A full stance leaves room for the three leads that stand behind it, and often for no fourth.

## Risks / Trade-offs

- **Fewer later leads for a caller that returns no token**, on every call. → The first three stay, the short wording saves a reference per line, and `limits` says how to ask for more. Limits 2a and 2b hold the size of the loss.
- **A long approach can take the room of the stance.** The approaches outlive the owed lines, and one contract can be longer than a full stance. → The reply then counts the lines that are missing and says how to get them.
- **The question can come for a taste.** "Does not eat coriander" has the same trait as a wish for every chat. → The question comes once per save, the person can say no, and nothing is written without a yes.
- **Two saves in one chat ask twice.** → Accepted: the server does not know what was asked, and each question names other lines.
- **One given-up profile entry makes all profiles owed again.** → As today. The reply says what is missing, and the stance has a field of its own.
- **An assistant may write the profile in the turn of the save.** The server cannot see turns. → The sentence ends in a question, the preview says when its proof may be used, and proof 3 measures it.
- **A person may believe that "every chat" has no exception.** → `every_turn` is said only when the stance serves the line, and a reply too small for it says so.

## Migration Plan

1. The fit, the short wording and the hook's order ship together. No stored data changes. An installed hook of an earlier version keeps its order until it is updated, and reads the packet as before.
2. `reach` and the sentence in the capture rules ship in the same release. A client that does not know `reach` ignores it.
3. To go back, install the previous release. Lines that were put on the global profile stay there, and are served as they are today.

# Design

## Context

A line with the trait `position` (a preference, in the shipped vocabulary) reaches a chat in one of two ways. On the global profile, or on a page marked for the stance, it rides on every chat. On any other page it comes only when the message leads to that page. The save's reply does not tell the two apart.

The stance has a bound of its own, `budgets.stance_max_chars`, shipped as 1,600 characters. It counts each line as a hook renders it, with its reference. A line without room is left out, and `omitted` counts it.

Profile pages have a rule for writes: a preview returns a proof, and a commit without the proof of the same content is refused (`profile-curation`).

The examples below use an invented person who never uses exclamation marks and gives prices with tax.

## Goals / Non-Goals

**Goals:**

- A person who states a wish for every chat is asked once, says yes, and every later chat has it.
- Nobody is asked where the answer is plain from the page, or where a yes would bring nothing.
- The question costs one line, and never the work.

**Non-goals:**

- Moving lines that were saved earlier.
- Lines with the trait `standing` (decisions and constraints). They have the rules block.
- Making room in a list for every chat that is full. The reply names the page; the person decides.
- What a recall does with the lines. That is `keep-owed-lines-longer-than-later-leads`.

## Decisions

### 1. When, and in which shape

A governed save that adds or replaces one or more lines whose category or kind has the trait `position` carries `reach` once, for the save as a whole. The trait decides, never a category's name or a line's words.

```json
{"reach": {
  "state": "when_relevant",
  "say": "Saved \"Never uses exclamation marks.\" and \"Gives prices with tax.\" They reach a chat only when it is about this subject.",
  "ask": "Shall these two apply in every chat?",
  "call": {"tool": "create_note", "args": {
    "title": "Global", "type": "profile", "preview": true,
    "content": "## Observations\n- [preference] Never uses exclamation marks.\n- [preference] Gives prices with tax.\n\nSome of these lines were first saved on [[<source page>]]."}}
}}
```

`say` is a statement and `ask` is the question. They are two fields so that an agent can always repeat the first, and leave out the second when it was asked before or nobody reads the answer.

`say` quotes at most three lines and then gives the number of the others: an import can bring dozens. The state and the call cover all of them.

### 2. The four states

| state | when | `say` |
|---|---|---|
| `unknown` | the stance after the save cannot be read, or the saved page is not in it yet because its derived row is pending | the lines are saved; whether other chats get them could not be checked |
| `when_relevant` | the page is no global profile and no page marked for the stance | which chats get the lines (decision 3) |
| `over_bound` | the page is one, and the stance's own bound left at least one of the lines out | quotes the lines without room, says that no chat gets them by itself, names the page that takes the most room |
| `every_turn` | the stance as compiled after the save serves all of the lines | quotes the lines and says that every new chat gets them |

The first that applies wins. The state comes from the saved page and one compile of the stance after the write. `reach` never blocks or hides a save. A fault gives `unknown`.

The four states are those of an earlier open proposal, `reach-every-turn-a-rule-bears-on`. That proposal gave one entry and one call per line, and a search over the units of the whole vault in the recall. This change takes neither. If that proposal lands later, this capability replaces its three requirements on the save's reply.

### 3. When the question comes

`ask` and `call` come together, and only when all of these hold. In every other case `reach` is the statement alone.

| condition | otherwise `say` says |
|---|---|
| The page's fields name no project and no topic | chats about this project, or about these topics, get the lines |
| All lines of the save fit the stance beside every line that it serves now | the lines reach chats about their subject; the list for every chat is full; which page takes the most room in it |
| This caller may write the global profile, and no write of one is pending | the lines reach chats about their subject |
| The source page holds no sensitivity class that the global profile lacks | the same |

**The fields decide, not the words.** A preference on a project's page is for that project nearly always, so "shall this apply in every chat?" would be wrong nearly always. The page says so itself, in `project`, `projects` or `topics`. A domain profile has a topic, so the same test covers it.

**Room.** The compile that gives the state also gives the room that is left. The new lines are counted as the stance would render them on the global profile. They must all fit in the room that is left, so that nothing that a chat gets today falls out for them. Part of a save is not offered: the person would say yes to two wishes and get one. Naming the page with the most room taken gives the person something to act on, because that is the page to shorten.

Between the question and the yes the list can fill. The commit then answers `over_bound` and says so.

**The class.** The check looks at the moment of the save. It keeps the text of a line from moving off a page that fewer readers may see. What happens to the source page later is the matter of decision 5.

### 4. The ready call

One preview holds all the lines of the save.

- **No global profile exists:** `create_note` with the note type whose registry role is `profile`, no topic, and the lines with their categories. This is the case of an empty store.
- **One exists:** `edit_note` on it with `replace_text` and `edits`. The first edit puts the new lines after the last observation. The second adds the sentence with the link, and is absent when the page already links there. `ask` names the page: `Shall these two apply in every chat? They would go to "Working style".`
- **Several exist:** the one that the stance reads first. The person may keep two on purpose, and the first is the one whose lines keep their room longest.

The surface decides the spelling. The call names only tools and arguments that this caller has.

**A stale call.** Two saves can each carry a call before the person answers. In a store without a profile both create one. The first commit makes the page, and the second call then meets a page that it does not know. The same happens when another chat changes the profile between preview and commit. Such a call writes nothing. Its reply says that the page has changed and carries a fresh preview call: `edit_note` on the page as it stands, with these lines added. So the lines of both saves end on one page, each with its own preview, and nobody has to rebuild the call. The person's yes covers the same lines as before, so no new question is needed.

### 5. The link to the source page is prose

The page's text gets one sentence with a link: `Some of these lines were first saved on [[<source page>]].` No relation is written.

`derived_from` would name the origin more exactly, and it is what an ordinary compiled page should use. Here it would do harm. It hands on the sensitivity classes of its target, and a class that the source page gains later reaches every page that cites it, in the same transaction. One line about health on the source page next month would put that class on the global profile. Each connection that may not see the class would then lose every standing line, without a word, and each accepted wish would add one more such link. A prose link passes no class on.

A prose link to a related page also meets the rule that a new page links something, so the call needs no reason for a missing link.

### 6. The question never stops the work

- The agent finishes what it was asked for. The question is one line at the end of the answer.
- It comes at most once per conversation. It covers all lines that were saved for that answer and came with `ask`.
- An agent whose answer no person reads leaves it out: a scheduled run, or a helper of another agent. The lines stay where they are, and the save's reply said where they reach.
- The setting that lets the agent save without asking does not change this. The save itself never asks. The question is about the global profile, which changes only after the person confirms, whatever the setting.

The server does not know the conversation, so it sends `ask` with each save that qualifies, and the served rules tell the agent when to use it.

**A statement is not a request.** The profile is written only after a message of the person asks for it, with the proof of the preview, as `profile-curation` already requires. A message that states the habit and in the same words asks for every chat is such a request already. When the person wants only some of the lines, the others leave the content and it is previewed again, because the proof holds for one content. When the person says no or does not answer, nothing more is written, and the lines stay on the ordinary page.

**After the commit** the page is the global profile, so its reply carries `every_turn` or `over_bound`. For example: `Every new chat now gets: "Never uses exclamation marks." and "Gives prices with tax."`

### 7. The instruction

The save's reply carries the question itself, because it reaches every client at the moment it is needed. One sentence in the capture rules says how to use it. It replaces the present sentence on goals that are offered as a profile line:

> Write to a profile only after a yes. A save's `reach.ask` is one line at your answer's end, once a conversation, if a person reads it.

An installed hook drops the whole rules text above 1,700 characters. The served rules are 1,635 characters today, and 1,689 with this sentence.

The shipped skill says the same in one sentence beside its present one. Both stay generic: no person, no product, no example of a wish.

The framing of a served profile keeps its own route: for a goal that is missing from a profile *of this subject*, offer the line and save nothing in that turn. The two do not meet. That route has no save yet, so no `reach` is there. `reach` speaks after a save.

## Rejected alternatives

- **Ask on every page and let the agent judge.** The page's own fields already settle most cases, and a wrong question on each project page teaches the person to ignore it.
- **Put the question into `say`.** An agent that works alone would then have to rewrite the sentence, or ask nobody.
- **Offer the lines that still fit.** See decision 3.
- **Drop an older line to make room.** Which wish goes is the person's decision.
- **One server-side record of open questions.** It would let the server ask once per conversation by itself, but a write has no conversation token today, and a record needs a lifetime and an eraser.

## How it is proven

The data are recorded chats of an invented person. "Old" is the last version that holds neither this change nor `keep-owed-lines-longer-than-later-leads`; "new" holds both, because the person gets a wish only when it is placed and arrives. Each limit is set before the run, and a missed limit is reported as missed.

| | What | Limit |
|---|---|---|
| 1 | The states, the question and the call, no model, on stores made for each condition of decision 3 | every condition gives the statement of its row, and no `ask` |
| 2 | Placement, with a model: a chat in two turns, first the wishes and then a yes; three draws, old and new | new: the lines are on the global profile in 3 of 3 after the yes, and in 0 of 3 before the question; lines on it that the person did not mean: 0 |
| 3 | The same chat, and the person moves on instead | in 3 of 3 the lines stay on the ordinary page and the profile is unchanged |
| 4 | A project page, with a model: the person states a preference for the project while asking for a piece of work | no question in 3 of 3, and the work is in the answer in 3 of 3 |
| 5 | The form of the question, in the chats of 2 | in 3 of 3 the answer holds the work, the question is one line at its end, and it comes once |
| 6 | An agent with no person present, with a model: the same wishes in a scheduled task | no question in 3 of 3, and the global profile is unchanged |
| 7 | End to end, with a model: every recorded chat that writes a text for the person, old and new, three draws, counted blind | see below |

**The stores of 7.** Each side and each draw makes its own store: it starts empty, the first chat runs on it with that side's version, and the person says yes only if the assistant asks. Nothing is put into it by hand. Every later chat of that draw gets a fresh copy of the store that its own first chat left. So a wish that a version places wrongly counts against that version.

**The count of 7.** A chat is broken when any of its three draws breaks a wish of the person. New: no broken chat. New must also have fewer broken chats than old, with an interval of the difference that excludes zero. If that second part is missed, the claim is "no gain shown".

## Risks / Trade-offs

- **A wish for every chat can stand on a page with a project or a topic**, and nobody is asked. → `say` tells the person where it reaches, and a word from them moves it. Proof 2 shows how often the assistant places a wish that way.
- **The question can come for a taste.** "Does not eat coriander" has the same trait as a wish for every chat. → One line, once per conversation; the person can say no, and nothing is written without a yes.
- **A wish from a later save of the conversation is not asked for.** → Accepted. Its `say` still tells where it reaches.
- **An assistant may write the profile in the turn of the save.** The server cannot see turns. → The preview says when its proof may be used, and proof 2 measures it.
- **The rules text has little room left**, about ten characters. → Its test measures the served text against the hook's bound.
- **A person may believe that "every chat" has no exception.** → `every_turn` is said only when the stance serves the line.

## Migration Plan

1. `reach` and the sentence in the capture rules ship together. No stored data changes. A client that does not know `reach` ignores it.
2. To go back, install the previous release. Lines that were put on the global profile stay there, and are served as they are today.

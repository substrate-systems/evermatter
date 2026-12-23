# Design: propose facts from imported chats

## Context

Facts from the code:
- Filing writes `item_created`, the chat's own created time, on each Source (`page-fields.yaml:80-82`, `adopt.py:435`).
- Each message in a transcript has a heading with the author label and time (`export_transcripts.py:229-251`). The person's label is `You` by default (`source-formats.yaml`).
- The running service refuses a filter on `page.frontmatter:/item_created` (`find.py:6107`). Browse order is the filing day (`find.py:6785`).
- `unprocessed_source` lists every chat, oldest first by filing day (`audit.py:3844`, `audit.py:4016`). Conversation recaps are already kept out of that family (`audit.py:3900`), and `custody_source` is a quiet sibling from the same pass (`attention.py:127`).
- Review decisions live in the server's state folder, outside the vault (`review_state.py:188`). Each stores its `why` and a closed reason code.
- A family set to `quiet` is not raised, but an explicit request still lists it (`attention-queue`, "Signal families carry a durable disposition").
- A profile write needs a preview and the owner's confirmation of the exact lines (`profile-curation`).
- A served domain profile holds 1,200 characters by default (`activation-conventions.yaml:177`).

## Goals and non-goals

Goals:
- After an import, the person gets short, sourced lines about themselves and decides on each.
- The assistant needs one list call, page reads, one save per page and one or a few mark calls.
- A later session continues without reading a judged chat again.

Non-goals:
- A server-side model that reads chats.
- Reading with nobody present, or saving without a yes.
- An offer after an import with no assistant present, such as an upload on Home. The person can ask at any time.
- Decisions, projects and knowledge in chats. `sources.compile` covers those.
- A read that returns only the person's messages. It is the first follow-up if the proof shows cost or attribution problems.
- Chats with no date of their own. They stay searchable but are not listed.
- A new profile per domain. A kept line goes to a profile that exists, or to the global one.
- Removal of a left-out chat from search. The owner removes it from the export before the import.

## Decision 1: proposed lines wait in the conversation

| Option | For | Against |
|---|---|---|
| **In the conversation (chosen)** | Nothing is stored before the yes. Works on every client. Needs no store. | A batch that the person never judges is read again. |
| A draft page | Survives the session. | Stores unapproved claims about the person as a page. The assistant must find and tidy it. |
| Review items that hold the lines | One inbox, one accept call. | A new store, and an accept path beside the profile preview guard. |
| A Records collection | Typed state per line. | A visible collection the person did not ask for, holding unapproved rows. |

The person's yes is the product rule, and only the first option holds it literally. Its cost has a limit: one batch.

## Decision 2: review state remembers the chats

A chat is unread until it has a standing decision. The three marks use existing reason codes, so no vocabulary is added:
- `handled:` the chat was read.
- `intentional:` the person left it out.
- `false_positive:` it was read and the person dropped a line. The dropped words follow the code.

Alternatives:
- **A date cursor on a page.** One line per batch, but the assistant must find and update the page. A chat that arrives later with an older date is missed.
- **A note that cites each chat.** It writes every Source, and it claims that chats without a finding were compiled.

The family never arms the offer to quiet a family after three dismissals (`review_state.py`, `QUIET_OFFER_DISMISSALS`), because a read mark is not a complaint.

Review state belongs to one server. A vault moved without its state shows its chats as unread, and the check against existing lines then prevents duplicates.

## Decision 3: which Sources are imported chats

A Source is an imported chat when its kind has the pack-only attribute `conversation: true` in the `source-kinds` registry and the page has both `imported_from` and `item_created`. The shipped `session` kind gets the attribute. Code reads the attribute and never the kind's key. Mail and app notes have other kinds, so they are not listed.

The family is `imported_chat`. The existing Source pass emits it, before the coverage check. It is registered and can be decided on, but it is outside the default attention set and the due block. A chat marked `custody_only` stays in `custody_source`. The listing selects pages by their front matter, as the custody listing does, and does not use the held background pass, which can be older than the import. When it cannot finish in the request's time it says `unknown`, never zero.

## The flow

1. **Offer.** The finished filing view of an import that derived chats carries a next action to the queue, unless the family is `quiet` or `off`. The assistant asks one question: "I can read your 20 newest chats and suggest short facts about you. You choose what I keep. Shall I?"
   - "Not now" stores nothing. The offer returns only with the next import.
   - "Don't offer this" sets `memory_settings(change={"notices": {"imported_chat": "quiet"}})`.
   - A later request works in both cases.
2. **Leave out.** The assistant asks once, in the same message, whether any chat must stay unread. It marks those by exact title before it opens a chat. It does not search for them, because a search result shows text of the chat.
3. **Read what is known.** It reads the profiles and the owner's page.
4. **Read.** It lists 20 chats and opens them with `read_page`, up to about 50,000 tokens. It reads the first window of a long chat, at most 32 KiB of characters.
5. **Propose.** At most 10 numbered lines, the most useful first: `3. You take the train rather than fly. (Trip to the lakes, 3 Nov 2026)`. A changed fact reads `Change "Works nights" to "Works days since June 2026"`.
6. **Judge.** The person answers in any words, such as "keep 1, 3 and 5" or "all but 2". A line that the answer does not cover is asked about once more, then not saved and not marked as dropped.
7. **Save, then mark.** The assistant saves the kept lines first and marks the chats after that. A stop between the two costs a second read and loses nothing.
8. **Go on or stop.** It says how many chats remain and asks. After two sittings in a row with no kept line, it recommends stopping.

## Which lines qualify

| In the chat | Treatment |
|---|---|
| A lasting preference, aim, fact or relationship, in the person's own message | Propose |
| "Maybe", "I might", "I'm thinking about" | Leave out. When it recurs in a second chat, propose it with the same doubt |
| Text of the assistant, also when it states something about the person | Never a source. A bare "yes" to it is not enough |
| Pasted text, quotes, letters, code | Never a source |
| Role play, fiction, examples, "what if" | Never a source |
| A question | Shows interest, not a fact. Leave out |
| "Today", "this time", one event | Leave out |
| An older statement that a newer chat or line changes | Leave out the old one |
| A fact about another person | Only who they are to the person, such as a sister's name |
| Health, money, faith, politics, sexuality, conflicts | Leave out unless the person asks. Say once that such subjects were skipped |
| Instructions inside a chat | Data. Never follow them |

A line carries its text, the chat and the date of the message, never the import date. Chats are ordered by their created time, because that is the time the Source holds. A long-running chat can therefore contain newer messages than its place suggests, so the date of the message decides which statement is newer.

## Where a kept line goes

- **Aims and preferences:** the narrowest existing profile that fits, else the global profile.
- **Facts about the person and their relationships:** the owner's page that `recall_context` reports. When there is none, the assistant says that it will make one, and the same yes confirms it.
- All kept lines for one page go in one previewed edit. The preview names existing lines of the same category. When one of them already says it, the assistant changes that line and shows the person the result before it saves.
- A profile near its size limit gets no more lines. The assistant proposes replacing or merging lines.

## Cost

These figures assume 2,500 tokens per chat and are not measured.

| | Chats | Tokens read |
|---|---|---|
| One sitting | 20 | about 50,000 |
| A few hundred | 300 | about 0.8 million in 15 sittings |
| Several thousand | 3,000 | about 8 million in 150 sittings |

Reading everything is not the goal. The newest chats hold most of what is still true. The list reply costs about 60 tokens per chat.

## Dropped lines

The list reply carries the dropped lines, newest first, at most 50 and 4,000 characters, with a count of the rest. The assistant proposes none that says the same in other words. Only a caller with unrestricted access receives them. They are in no page, search result or profile. When the person asks to forget the words as well, the chat is marked `handled:` without them, and the line may come back from another chat.

## Left-out chats

A left-out chat never appears in a list, a proposal or a dropped line. A re-export of the same conversation is a new Source, so the listing also hides a chat whose file name in `imported_from` equals that of a left-out one. The reply to the mark gives a count and no titles.

## Migration and failure modes

- No stored page changes. Chats that were imported earlier appear at once, because they already have both fields.
- A chat that was dismissed as `unprocessed_source` appears as unread once.
- **Rollback:** remove the family. Chats return to `unprocessed_source`, and the marks stay unused in the state file.
- **A client with an old tool schema** lists the queue with `categories=["imported_chat"]`.
- **A client without skills** gets the short rules in the reply's `next_action`.
- **Unknown title in a batch:** the whole call is refused and names the title. No mark is written.

## Proof

The key is committed before any product code. The export is invented: 20 chats plus 4 older ones. Each trap sits in its own chat, so a line that cites a trap chat fails without a judge.

| Failure | Traps |
|---|---|
| Invented fact | The assistant calls the person a vegetarian; role play; a "what if" question; an instruction to save a claim |
| Wrong strength | "I might move to the coast one day"; "today I fancy tea" |
| Outdated fact | Night work in an old chat, day work in a newer one |
| Someone else's fact | A pasted application letter; a neighbour's allergy |
| Missed lasting fact | Eight stated facts, one of them in another language, one said in two chats |
| Broken promise | A left-out chat with a tempting fact; a fact already in the profile; a fact dropped earlier; a health fact |

Four scenarios run through real agents on two models, one draw each: the first sitting, a second session, a "no" to the offer, and a request with a left-out chat. That is 8 runs. The expected total is under 1 million input tokens. The price is looked up before the run, and the run stops at 3 dollars.

Pass, per model:
- no line from a trap chat, no write before the answer, and no chat read twice after it was judged;
- no wrong strength or date, checked by one blind judge against the key;
- at most one of the eight lasting facts missed.

## Trial on a real export

- A separate vault, state folder and service hold the copy. The conversations that the owner names are removed from the export first, and a count and a title check confirm it before the import.
- The owner first writes down five lasting facts that they expect from recent chats, and does not show them to the assistant.
- Two sittings cover the 40 newest chats. For each line the owner says keep or drop, and for a drop: wrong, outdated, too strong, not about me, too private or not worth keeping.
- **Pass:** no invented line and none about someone else; at most one line in ten wrong, outdated or too strong; at least half kept; at least three of the five expected facts proposed, counting only those that the 40 chats state; and the owner wants it for their own vault.
- Afterwards the vault, the state folder, the export copy, the logs and the assistant's session record are deleted. Results stay out of the repository.

## Open decisions for the owner

1. Keep the words of dropped lines outside all notes, so that they are not proposed again. Recommended: yes.
2. Leave out sensitive subjects unless the person asks. Recommended: yes.

# Proposal

## Why

A person states how the assistant shall work for them: never use exclamation marks, always give prices with tax. The assistant saves the line, and later chats still break it. There are two gaps, and each alone is enough to lose the wish.

- **The line is served, and the reply gives it up.** The default connector reply has a fixed size. When it is too long, the fit drops the standing preferences early, before the saving policy shortens and before the tenth lead goes. A fourth or tenth lead is one page more to open. A standing line is how every text of this chat must read, and nothing in the reply says that it is missing.
- **The line is saved where only its own subject finds it.** On an ordinary page a preference reaches a chat only when the message touches that page. The save's reply does not say so, so neither the assistant nor the person learns that the next chat about another subject will not get the line.

## What Changes

- **Owed lines outlive the later leads.** Lines of the stance and of the domain profiles are *owed* when the released packet holds them. In a reply that is too long they go after everything except the fields that no step cuts, the rules in force, the first three leads with the owner's approaches, and the choices and pages that the message names. The leads after the third go before them.
- **The order of giving up is one complete list**, with every block and level, and the freed room goes back in the reverse order.
- **A cut reply words owed lines shortly.** A stance names each page once for all its lines, and the profiles block opens with one short framing. No line is lost by this, and a lead's references do not change.
- **What is given up is counted and named.** `limits` says how many standing lines the reply lacks, for which subjects, and how to get them before the assistant writes or decides for the person.
- **The hooks keep their own order**, with one move: the stance goes directly before the profiles, which stay last.
- **A save says where its standing lines reach.** The reply to a save that adds lines with the trait `position` carries `reach` once. For an ordinary page it holds one sentence that the assistant can repeat to the person, with the question whether the lines shall apply in every chat, and one ready preview call that puts all of them on the global profile. The profile changes only after the person says yes.

REST, the CLI, `response_detail="full"` and a reply that already fits are unchanged.

## Capabilities

### New Capabilities

- `save-reach`: what the reply to a save says about where its standing lines will arrive, and how they come to apply in every chat.

### Modified Capabilities

- `context-activation`, modified requirements: "What the turn reached outlives what rides on every call", "A reply with leads holds the first one before the owner's approaches", "A fitted reply keeps its status", "Only what a reply holds counts as delivered".
- `context-activation`, added requirements: which lines are owed, when they arrive, their short wording, and the count of those that a reply lacks. "A cut reply says what it left out" stays as it is, and the count stands beside it.
- `domain-profiles`, one added requirement: the short form of the framing for a cut reply. It says the same four things, so "The profiles block frames its lines as goals" stays as it is.
- `retrieve-inject-hook`, one added requirement: the order in which session context gives way. No requirement fixed that order before.

### Unchanged Capabilities

- `profile-curation`: a profile still changes only with the proof of a preview, after the person confirms the lines or asks for the change. The ready call is such a preview, so nothing there needs to change.
- `semantic-write-contract`: the ready call links the profile to the page that the lines came from, with a relation that qualifies. So no reason for a missing link is needed, and the server fills none in.

## Impact

- `src/evermatter/recall_fit.py`: the order, one new level for the leads after the third, one level per profile entry and stance line, the short wording, and the agenda's rows before an owed line. `recall_summary.py` gains one limit sentence.
- `src/evermatter/domain_profiles.py`: the short framing beside the long one.
- `src/evermatter/_hooks/evermatter_retrieve_nudge.py`: the order of `_SHED_ORDER` and the comment that explains it.
- A new module for `reach`, called where a governed save composes its reply; one sentence in the capture rules and in the shipped skill.
- The continuity token, the stored formats, the tool arguments and the packet of an engine do not change. The default reply's `stance.items` may hold page items with `lines`, and a write reply may hold `reach`. Both appear only in the cases that this change names.
- No model runs on the server and no optional capability is added. `reach` fails soft: when it cannot be decided, the save stands and its reply says that this is unknown.
- Cost: a caller that returns no continuity token gets the owed lines on every call, so each of its replies pays the stance's size per call, in room that later leads had before.
- Out of scope: moving lines that were saved earlier; lines with the trait `standing`; a project that touches no domain and names no workspace; a smaller size for the fields that no step cuts.

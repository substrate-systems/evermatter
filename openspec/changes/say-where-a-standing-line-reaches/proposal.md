# Proposal

## Why

A person states how the assistant shall work for them: never use exclamation marks, always give prices with tax. The assistant saves the lines on an ordinary page, and later chats still break them. On such a page a preference reaches a chat only when the message touches that page. The save's reply does not say so. Neither the assistant nor the person learns that the next chat about another subject will not get the line, and nothing offers the one step that would change it.

## What Changes

- **A save says where its standing lines reach.** The reply to a save that adds lines with the trait `position` carries `reach` once: a state, and a short statement that the assistant can repeat to the person.
- **On an ordinary page it also carries a question and one ready call.** The question is whether the lines shall apply in every chat. The call previews all of them on the global profile. The profile changes only after the person says yes.
- **The question stays away where it is wrong.** A page that names a project or a topic gets the statement alone. So does a save whose lines would not fit the list for every chat: the statement then says that the list is full, and which page takes the most room in it.
- **The question never stops the work.** It is one line at the end of the answer, at most once per conversation. An agent whose answer no person reads leaves it out.
- **The profile links the source page by prose.** A relation that hands on sensitivity classes would let one later line on the source page hide every standing line.
- **A stale call answers with a fresh one.** When the profile changed since the call was made, nothing is written, and the reply gives a call that keeps what the page now holds.

A save without a `position` line is unchanged.

## Capabilities

### New Capabilities

- `save-reach`: what the reply to a save says about where its standing lines will arrive, and how they come to apply in every chat.

### Modified Capabilities

None.

### Unchanged Capabilities

- `profile-curation`: a profile still changes only with the proof of a preview, after the person confirms the lines or asks for the change. The ready call is such a preview. A stale proof is still refused, and the refusal now carries the next call.
- `semantic-write-contract`: a prose link to a related page meets the rule on links, so no reason for a missing link is needed, and the server fills none in.

## Impact

- A new module for `reach`, called where a governed save composes its reply, for `create_note`, `add_observation` and `edit_note`; the replies of a stale profile write.
- One sentence in the capture rules in place of the present one on goals that are offered as a profile line, and one sentence in the shipped skill.
- A write reply may hold `reach`. The tool arguments, the stored formats and the packet of a recall do not change.
- No model runs on the server and no optional capability is added. `reach` fails soft: when it cannot be decided, the save stands and its reply says that this is unknown.
- `keep-owed-lines-longer-than-later-leads` makes a standing line arrive in a reply that is too long. It does not need this change. Without it this change still works, and a long reply can then drop the line.
- Out of scope: moving lines that were saved earlier; lines with the trait `standing`; making room in a list that is full.

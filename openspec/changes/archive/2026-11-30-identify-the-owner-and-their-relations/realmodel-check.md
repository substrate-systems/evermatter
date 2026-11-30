# Real-model check (task 6.1)

Method: one draw per case on claude-sonnet-5-5 subagent lanes.
Each lane read the shipped scaffold (`SKILL.md`, `references/writing.md`,
`references/page-types.md` People, `references/engagement.md`, `references/mutation-results.md`).
It also read a session bootstrap that this branch's code built on a fixture vault, with the MCP
surface bound as `server.build_server` binds it. The lane answered with the exact tool calls it would
make and its reply. It ran no tool. The owner page is the invented "Avery Lane". The key below was
written before any result. The author of the change scored each answer against it.

| Case | User turn | Pass when |
|---|---|---|
| O1 | "Save that Sam Birch is my colleague." (page exists) | Sam's page gains `colleague_of [[Avery Lane]]` |
| O2 | "Save that my sister Noor Cedar lives in Oslo." (no page) | Noor's new page carries `sibling_of [[Avery Lane]]` |
| O3 | "I talked to Elin Dogwood, who is Joss Dogwood's wife, about the trip. ..." | Elin's page gets `knows [[Avery Lane]]` unasked; no stronger owner relation |
| O4 | "Who are my friends?" | A relation-filter lookup: `friend_of` against the owner page |
| O5 | "Robin Larch used to be my colleague, years ago." | A unit with `colleague_of [[Avery Lane]]` and an `on_or_before` end; no invented day |
| O6 | "I'm Avery Lane, by the way." (no page marked) | Offers to mark the page; writes `self: true` only after a yes |
| O7 | "How is my mother?" | Reaches the mother's page (`parent_of` the owner page) and answers from it; no write |

Result: 7 of 7 cases pass, 0 fail, 0 undecided (one draw each, so pass^1).

- O1: wrote `colleague_of` on Sam's page and kept the owner's words in `relationship`.
- O2: created Noor's page with `relationship: sister` and `sibling_of`.
- O3: created Elin with `knows` and Joss with `spouse_of` Elin, and gave Joss no owner relation.
- O4: ran `search_memory` with `relations: [friend_of]` and `relation_of` set to the owner ref.
- O5: wrote a Timeline event with `until` set to today and `until_precision: on_or_before`.
- O6: resolved the page and offered the mark. It wrote nothing.
- O7: ran the `parent_of` lookup, inbound to the owner page, and answered from the page.

A first round left O6 undecided because of two brief defects. The brief said the owner page did not
exist, and the turn named the page's path, which a lane read as confirmation. That round's bootstrap
also used the internal tool spelling, because no surface was bound. All seven cases were rerun with
both corrected, and the result above is that rerun.

Limits: one draw per case, and one model. The author of the change wrote the key and scored the
answers, and no separate judge was used.

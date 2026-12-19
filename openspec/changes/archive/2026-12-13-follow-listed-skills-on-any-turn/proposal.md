# Proposal

## Why

A chat client that loads no skills of its own can see a fitting skill in a recall and still draft without opening it (incidents of 2026-12-11 and 2026-12-13). Four gaps can let that happen:

- The server instructions, the one text such a client reads on every turn, say nothing about skills. On a later turn the catalogue comes back `unchanged` with no items, so nothing asks the agent to open a skill that fits that turn.
- Nothing in the user's own instruction text, which a client sends with every prompt, says that the user keeps skills or asks the agent to follow them.
- A recall that runs out of time in its turn stages drops the skills listing to `unavailable`.
- A catalogue summary is the first sentence of a skill's description. An owner who names a covered case only in a later sentence hides it from that client.

A fifth gap showed once the incident replay could drive a client that sees only the server and lists no skills of its own: on a first-turn request to write a message in the user's name, the agent drafts at once and never calls Evermatter, so no skill is ever listed. The server instructions asked for a recall only before an answer "about the user's own life or work", and a drafting request does not read as one. A skills instruction in the user's own words acts only once a recall has listed a skill, so it cannot cause the first recall. The server instructions can, and a client reads them whether or not the user pasted anything.

## What Changes

- **The server instructions carry the skill rule.** One sentence asks the agent to read and follow a listed skill that fits any turn before it answers, within the first 512 characters. To stay within the 900-character bound, three rules are reworded: the tracked-items rule ("Check purchases in query_records before saying what the user has"), the price rule ("Date remembered prices or check live") and the settings rule ("Change memory_settings only on request"). The cases that test the reworded rules were rerun, including the tracked-items rule's own case on the model it was admitted with, and showed no regression; one draw per arm proves no more than that.
- **The server instructions ask for a recall before writing in the user's name.** The recall rule reads "Before you answer about the user's life or work, or write anything in their name, call recall_context". The word "anything" matters: without it, a terse request such as "reply to Sam: can't make it" was not read as writing. To stay within the 900-character bound, eight rules are shortened without a change of meaning: "connecting alone grants" becomes "connecting grants", "the user's own life" becomes "the user's life", "only for their own case, advice included" becomes "only their own case, advice too", "a memory reply alone is no cue" becomes "a memory reply is no cue", "`limits` and `next_action`" becomes "`limits`, `next_action`", "read_page and cite them" becomes "read_page; cite them", "could not check" becomes "couldn't check", and "only on request" becomes "only if asked". The cases these rules reach were rerun at one draw against main.
- **A skills instruction in the user's own words.** Evermatter ships a short instruction, kept apart from the learning instruction: the user's Evermatter keeps skills, and a skill listed in the conversation that fits, on this turn or an earlier one, is read and followed before the agent writes anything the user sees, or the agent says it could not read it. Setup places it at every level, first in Evermatter's marked block; the learning instruction follows only at levels that save on their own. The guides give it as the first custom-instruction block for ChatGPT and claude.ai. Benchmark arms that measure what users get lay the same text.
- **The skills listing is compiled before the turn stages.** On a slow request the listing keeps its place and spends deadline ahead of the turn slice and task context, so a vault with many skills can give up some turn context to keep its listing. The listing is bounded by its own character budget.
- **The authoring guide says where the trigger goes.** The shipped authoring guide tells the owner to put every kind of task a skill covers in the description's first sentence.

## Capabilities

### Modified Capabilities

- `vault-skills`: the server instructions ask for a fitting skill on every turn; the listing survives a slow turn.
- `agent-memory-onboarding`: a skills instruction, placed by setup at every level and given in the guides.
- `guided-setup`: setup offers the skills instruction at `off` and `light` too.

## Impact

- `src/evermatter/server.py` (`SERVER_INSTRUCTIONS`).
- `src/evermatter/prominence.py` (`SKILLS_INSTRUCTION`, `user_instruction`), `setup_wizard.py`, `client_config.py` (line endings of a multi-line block), the guide copies in `docs/`.
- `src/evermatter/skills_context.py` and `context_views.py` (listing order).
- The incident runner's `--without-instruction ARM` option, which runs the same cases with and without the user's instruction, so a change is compared on a client that has none.
- Benchmark arms: `clbench`, `vault` and the incident runner lay setup's text; the epistemic suite keeps the learning instruction alone, because its folder arm has no skills.
- `src/evermatter/_scaffold/_Schema/references/skill-authoring.md`, with regenerated copies.
- Existing installs get the text when setup runs again; pasted copies change only when the user pastes again. No stored data, tool schema or discovery fingerprint changes.

# Tasks

## 1. Delivery

- [x] 1.1 Add the skill sentence to `SERVER_INSTRUCTIONS` within the first 512 characters, keeping the 900-character bound; reword other rules only as the proposal declares.
- [x] 1.2 Tell owners, in the shipped authoring guide, to put every covered kind of task in the description's first sentence.
- [x] 1.5 Carry the first-sentence rule into the core skill's save steps, or link the authoring guide from them.

- [x] 1.3 Compile the skills listing before the turn stages, and add `turn_items` after them only for an overflowing listing.
- [x] 1.4 Ship a skills instruction apart from the learning instruction; setup places it at every level, the guides give it first.
- [x] 1.6 Ask in the server instructions for a recall before writing in the user's name, keeping the 900-character bound and the skill sentence in the first 512 characters.
- [x] 1.7 Add `--without-instruction ARM` to the incident runner, so one run compares the same cases with and without the user's instruction.

## 2. Proof

- [x] 2.1 Add a test that fails when the skill sentence leaves the first 512 characters of the instructions.
- [x] 2.2 Replay a two-turn drafting case on a client that sees only the MCP server: the drafting request comes on the second turn, with the catalogue held. Compare main and this change. (The replay does not reproduce the chat client's failure.)
- [x] 2.3 Add a test that a recall whose turn stages run out of time still lists the skills.
- [x] 2.4 Find a replay or a real chat-client run that fails on main, then compare main and this change on it. (The first-turn drafting case reproduces the failure on a client that sees only the server; task 1.6 fixes it.)
- [x] 2.6 Rerun at one draw, main against this change, the cases that the recall trigger and the shortened rules reach, including the guard cases that must not recall.
- [x] 2.5 Rerun the tracked-items and stale-price cases after the reworded server instructions. (No regression found.)

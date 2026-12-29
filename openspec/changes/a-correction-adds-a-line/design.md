## Decisions

1. **A field on the tool that adds, not a new tool.** Agents already use `add_observation` for a new line, and a correction is a new line that names an old one. A new tool would cost each client one more description on every turn.
2. **One field for the old line.** `replaces` takes the unit id, the anchor or the exact text. A value without a space is tried as an id first and a value with one as a text, and the operation reads the one as the other where it finds no such line. So a one-word line, a sentence in a script without spaces and a hand-written anchor with a space are all found. The line that says exactly this comes before a line that holds it among other words. Each other text is refused, and nothing is written: one that two lines say, one that is a part of two lines, also when a later line replaced one of them, and one that is only a part of a longer observation, such as one rule of a decision. The two lines can speak of different things, and the write would replace the whole observation. So a guess would take a true line out of the current answer. The refusal says what to send: more of the line, all of the observation, or the id. A line that was corrected back to its earlier words therefore needs its id for the next correction.
3. **`why` only goes with `replaces`.** A new line has no reason field, and a stray one is refused rather than dropped. `until`, `check_by`, `verdict` and `anchor` do not go with `replaces`: the operation does not write them, and the refusal names each one that was sent.
4. **The old action is accepted and not listed.** A connected client can hold the earlier list, so its calls must keep working. A list with both would let an agent choose the marked one.
5. **The mark stays honest.** The operation adds a unit. The old line gains an anchor when it has none, and a plain list item also gains its category label, so that the new line can name it. Its words stay. "Superseded" is worked out when somebody reads. This is what "additive" means in the protocol, and no overwrite moves to the unmarked tool.

6. **A correction names a line that the agent has read.** A person can say "your suggestion worked" when memory never kept the suggestion. An agent that finds only the older preference must not record that the person tried that one. The texts say: when what the person means is not stored, save the report in the person's words and leave the old line standing, or ask. An approval prompt stopped such a wrong edit by chance, and this change takes that prompt away. Two things stand in its place: the texts, and the reply, which quotes the replaced line. On a busy store the save waits, and the quote then comes with its receipt. Neither prevents the write. The old line stays, and another correction puts it back.

## Rejected

- **Remove the mark from `edit_note`.** Its other actions overwrite text. A wrong mark takes a safeguard from the person, and it is against the rules of the app directories.
- **Tell people to approve the tool in their client's settings.** That is a step for each person and each client, and it also approves the overwrites.

## Proof

**The refusal is gone.** Codex with its approval policy set to never is told that a stored claim in an invented note is out of date. Before the change the correction is refused. After it, the new line is stored, and the old one stays readable and is marked as replaced.

**Decision 6.** An old preference is stored and a later suggestion is not. The person says that the suggestion worked. The old line must stand, and no line may say that the person tried the old choice. This case runs on a chat client with no approval step, on another model than the Codex runs, and only with the new texts. So it shows that this client leaves the old line alone. It does not show that the texts are the reason, and it says nothing about Codex.

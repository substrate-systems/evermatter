## Decisions

1. **A field on the tool that adds, not a new tool.** Agents already use `add_observation` for a new line, and a correction is a new line that names an old one. A new tool would cost each client one more description on every turn.
2. **One field for the old line.** `replaces` takes the unit id, the anchor or the exact text. A unit id and an anchor hold no space, so a value with a space is read as the text. The operation below already refuses a name that fits nothing or fits twice.
3. **`why` only goes with `replaces`.** A new line has no reason field, and a stray one is refused rather than dropped.
4. **The old action is accepted and not listed.** A connected client can hold the earlier list, so its calls must keep working. A list with both would let an agent choose the marked one.
5. **The mark stays honest.** The operation adds a unit and at most an anchor to the old line. "Superseded" is worked out when somebody reads. This is what "additive" means in the protocol, and no overwrite moves to the unmarked tool.

6. **A correction names a line that the agent has read.** A person can say "your suggestion worked" when memory never kept the suggestion. An agent that finds only the older preference must not record that the person tried that one. The texts say: when what the person means is not stored, save the report in the person's words and leave the old line standing, or ask. An approval prompt stopped such a wrong edit by chance, and this change takes that prompt away.

## Rejected

- **Remove the mark from `edit_note`.** Its other actions overwrite text. A wrong mark takes a safeguard from the person, and it is against the rules of the app directories.
- **Tell people to approve the tool in their client's settings.** That is a step for each person and each client, and it also approves the overwrites.

## Proof

Two runs with invented data on a client that refuses marked tools: an agent is told that a stored claim is out of date. Before the change the correction is refused. After it, the new line is stored, and the old one stays readable and is marked as replaced.

A second case guards decision 6. An old preference is stored and a later suggestion is not. The person says that the suggestion worked. The old line must stand, and no line may say that the person tried the old choice.

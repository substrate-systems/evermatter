# Tasks

The data of the proofs are recorded look-ups and chats of an invented person. "Old" is the version before this change on the same store.

## 0. The baseline

- [ ] 0.1 Run the recorded look-ups again on the old version with the positions block readable, for the small store and for a store whose stance is at its bound; verify that every reply records its leads, its owed lines and its blocks, and that no reply calls positions unavailable. Every later comparison uses this run.

## 1. The cases of the fit

- [ ] 1.1 State as tests on the released packet: what is owed and what is not, the whole order of design decision 2 (one packet that holds every block, cut one step at a time), the order of putting back, the agenda's rows before an owed line, and the refusal of a reply with only a stance; verify that they fail before the change.
- [ ] 1.2 State the short wording as tests: one page, two pages, two pages in turn, a ref without a unit, the short framing, a reply that only the rewording makes fit, and a reply that fits as released; verify that they fail before the change, except the last.
- [ ] 1.3 State the token as tests: a whole reworded stance is held, one lost line or entry makes the block owed again, and an `unchanged` profile entry that was left out stays held; verify that the last fails before the change.

## 2. The fit

- [ ] 2.1 Word the owed blocks shortly before the first step, with the generation taken before; add the short framing beside the long one in `domain_profiles`; verify 1.2, and that the comparison of two engines' replies calls the two forms equal.
- [ ] 2.2 Put the order in `_STEPS`: the `unchanged` entries, the leads after the third, the owed entries, the owed lines, then the third and second lead; verify the order cases of 1.1 at every size from 500 to 8,000 characters in steps of 50, with escaped and non-Latin text.
- [ ] 2.3 Count the owed lines in the choice of the status form, below its shortest form; verify that the agenda gives up its rows for a stance line and for nothing after it, that the words of the status stay, and that no size loses a first lead or a rule that the old version held.
- [ ] 2.4 Count and name what was given up: `stance.omitted`, `domain_profiles.omitted` and the sentence in `limits` in every form of the status, with `read_page` in place of the recall at the largest size; verify each count against the packet over the sizes of 2.2.
- [ ] 2.5 Keep the token's field for an `unchanged` entry and take it away for an owed one; verify 1.3 over three calls that each return the token.

## 3. The hooks

- [ ] 3.1 State the order of design decision 7 as a test of the session context at falling caps; verify that it fails before the change.
- [ ] 3.2 Move the stance directly before the profiles in `_SHED_ORDER` and correct its comment; verify 3.1, that a stance shown in part is not recorded as held, and that the hook's parity and packaging checks pass on every copy of the hook.

## 4. The save side

- [ ] 4.1 State `reach` as tests: the four states, one entry for a save of three lines, no entry without the trait, a category that only the vault marks, a fault after the commit, and no read of a page other than the saved one and those of the stance; verify that they fail before the change.
- [ ] 4.2 Add `reach` where the governed saves compose their reply, for `create_note`, `add_observation` and `edit_note`, in the default and the full form, and decide it again when the reply is released; verify 4.1, and that the default form keeps the field.
- [ ] 4.3 Build the ready call for a store without a global profile and for one with a profile (observations last, relations last, a link that already stands); verify that each call runs unchanged on the typed tools and on the leaf commands, returns one proof, asks for no link reason, and that the commit with that proof holds every line.
- [ ] 4.4 Leave the call and the question out for a caller that may not write the profile, for a pending global profile and for a source page with a sensitivity class that the profile lacks; verify each, and that no reply names a profile that the caller may not see.
- [ ] 4.5 Replace the sentence on profile lines in the capture rules, and add one sentence to the shipped skill and its generated copies; verify the hook's bound for the rules, the scaffold's leak test and the packaging checks.
- [ ] 4.6 Run the whole route on an empty store through the connector's handler: a save, `reach`, the preview, the commit, and the first recall of a new chat about another subject; verify that this recall's stance holds the lines.

## 5. The proofs

- [ ] 5.1 Arrival, no model: the person's three wishes stand on the profile page. Limit: all three whole in every recorded look-up that is asked without a token; asked again with the token, the stance is `unchanged` and no lead is lost.
- [ ] 5.2 Leads, no model, small store with three stance lines. Limit: no reply under 4 leads unless its packet holds fewer, and a mean loss of leads of at most 25 % against 0.1.
- [ ] 5.3 Leads, no model, store whose stance is at its bound. Limit: no reply under 3 leads unless its packet holds fewer; report the mean loss.
- [ ] 5.4 The read engines and the hooks: run the cases of 5.1 to 5.3 on the packets of each read engine and on any port of the fit, and the hook on the same packets. Limit: the same limits and equal replies from equal packets; for the hook, the order of design decision 7.
- [ ] 5.5 Placement, with a model: the first chat as two turns, the wishes and then a yes, three draws each for old and new. Limit for new: the lines are on the global profile in 3 of 3 after the yes, and in 0 of 3 before the person was asked.
- [ ] 5.6 Placement, with a model: the same first turn, and the person moves on. Limit: in 3 of 3 the lines stay on the ordinary page and the global profile is unchanged.
- [ ] 5.7 End to end, with a model: every recorded chat that writes a text for the person, old and new side by side from the first chat's store, three draws, counted blind. Report "right on 3 of 3" per chat. Limit: new breaks the wish in no chat on all three draws where the line was owed, and is right on 3 of 3 in more chats than old with an interval that excludes zero. If the second part is missed, the claim is "no gain shown".
- [ ] 5.8 Record for each proof its limit, its result and whether it was met, a missed one too. Keep the measured numbers out of the repository.

## 6. Delivery

- [ ] 6.1 Add the user note, regenerate the derived artifacts, and run the strict gate and the privacy gate; verify that each passes.
- [ ] 6.2 Synchronise the four capability deltas and archive the change in the delivery that ships it; verify the strict gate again.

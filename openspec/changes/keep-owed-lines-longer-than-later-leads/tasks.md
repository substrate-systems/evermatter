# Tasks

The data of the proofs are 29 recorded look-ups and the recorded chats of an invented person. "Old" is the version before this change on the same store. Only 5.9 needs a model.

## 1. The order is measured first

- [x] 1.1 Write a script that computes proof 3 on the recorded replies: it puts a full stance and a touched profile of three lines into each (the sizes that the design names), and cuts it with the new order, short wording and sentence. Limits for the first call: the profile whole in at least 25 of 29, the first half of the stance whole in 29 of 29, everything that is missing counted in 29 of 29. Limit for the second call: the whole stance in 29 of 29. Decided: the first order missed the limit for the whole profile, because the leads' paths, the definitions and the third lead took its room.
- [x] 1.2 Add the step of one reference per lead and run the script again; if it still misses a limit, bring the order back for a decision. Decided: that step alone did not reach the limit. So the definitions go before any owed line, and the third lead goes before the profile entries. The order of design decision 2 meets the limits for the lines on both calls, the second with the token that the first really gave. The floor of leads is now two on a first call that owes a profile, and three on every call that owes no profile.
- [ ] 1.3 Run the recorded look-ups again on the old version with the positions block readable, for the small store and for the store of proof 3; verify that every reply records its leads, its owed lines and its blocks, and that no reply calls positions unavailable. Every later comparison uses this run.

## 2. The cases of the fit

- [ ] 2.1 State as tests on the released packet: what is owed and what is not, the whole order of design decision 2 (one packet that holds every block, cut one step at a time), the order of putting back, and the refusal of a reply with only a stance; verify that they fail before the change.
- [ ] 2.2 State the short wording as tests, for the stance and for a profile entry: one page, two pages, two pages in turn, a ref without a unit, a line with categories and a review date, the short framing, a reply that only the rewording makes fit, and a reply that fits as released; verify that they fail before the change, except the last.
- [ ] 2.3 State the token as tests: a whole reworded stance is held, one lost line or entry makes the block owed again, an `unchanged` profile entry that was left out stays held and is not named in `omitted`; verify that the last fails before the change.
- [ ] 2.4 State the agenda as tests: a packet with rows for today, overdue, awaited items, the next days and agreed follow-ups, beside a full stance and ten leads; verify that the rows for today and overdue stay with state and id before the second lead and any owed line, that the other rows become counts first, and that a skill of the turn never costs the agenda a row.
- [ ] 2.5 State the reference of a lead as tests against `read_page`'s own resolver: a page with an id, a page without one, a page that moved, a restricted caller, two visible pages with one id, and a twin that the caller may not see; verify that each reference that a cut reply keeps opens the lead's page for that caller, that the hidden twin changes nothing in the reply, that `next_action` names the reference that is there, and that the list of pages read from the served-context row is the same as before.
- [ ] 2.6 State the definitions as tests: they leave before the first owed line and after the agenda's other rows, `definitions_omitted` counts them, `omitted` and `limits` say nothing of them, the token keeps the block's field, and a definition that no held entry uses does not come back; verify that they fail before the change.

## 3. The fit

- [ ] 3.1 Word the owed blocks shortly before the first step, with the generation taken before; add the short framing beside the long one in `domain_profiles`; verify 2.2, that the served-context row still names each line by its own ref, and that the comparison of two engines' replies calls the two forms equal.
- [ ] 3.2 Put the order in `_STEPS`: the leads' second reference, the `unchanged` entries, the leads after the third, the agenda's other rows, the definitions, the stance beyond its first half, the third lead, the profile entries, the first half of the stance, then the second lead; verify 2.1, 2.4, 2.5 and 2.6 at every size from 500 to 8,000 characters in steps of 50, with escaped and non-Latin text.
- [ ] 3.3 Read half of the stance's bound, and in one batch the leads whose own reference opens, in the seam that calls the fit; verify that a reply that fits costs no extra read, and verify the first half against the bound's own count for lines of equal length, for one line longer than half, and for a vault with its own bound.
- [ ] 3.4 Try the steps in their order instead of halving their range; verify the case of one short line at every size within 200 characters of the size at which it fits, and that the time of a cut reply stays within the present budget of the connector's last step.
- [ ] 3.5 Count and name what is missing: `stance.omitted` (also in a reply that fits), `domain_profiles.omitted`, and the sentence in `limits`, whole, short and absent as design decision 6 says and short before the second lead goes, with `read_page` in place of the recall at the largest size; verify each number against the packet over the sizes of 3.2, for each cause alone and for both, with the wording that the design gives for each.
- [ ] 3.6 Keep the token's field for an `unchanged` entry and take it away for an owed one; verify 2.3 over three calls that each return the token.
- [ ] 3.7 Compare old and new over the sizes of 3.2 on every recorded look-up, and on a packet with two rules, an owed stance and no lead; verify that no size loses a first lead or a rule that the old version held, and that no size becomes a refusal.

## 4. The hooks

- [ ] 4.1 State the order of design decision 9 as a test of the session context at falling caps; verify that it fails before the change.
- [ ] 4.2 Move the stance directly before the profiles in `_SHED_ORDER` and correct its comment; verify 4.1, and that the hook's parity and packaging checks pass on every copy of the hook.
- [ ] 4.3 State the kept token as a test over two requests with a token that the service minted: the first session context cuts the stance, a second one cuts a profile, a third shows all; verify that before the change the second request answers `unchanged` for the block that was cut.
- [ ] 4.4 Take the field of a standing block that was not shown whole out of the token before the hook saves it, and keep the previous token when it cannot be decoded; verify 4.3, that the map stays `unchanged` on the second request, that the names of the fields in the hook equal the service's, and that with a cap that never fits the blocks three prompts each stay within the cap and send no more requests than without a cut.

## 5. The proofs

- [ ] 5.1 Arrival: the person's three wishes stand on the global profile. Limit: all three whole in every look-up that is asked without a token; asked again with the token, the stance is `unchanged` and no lead is lost.
- [ ] 5.2 Leads, small store with three stance lines. Limit: no reply under 4 leads unless its packet holds fewer, and a mean loss of leads of at most 25 % against 1.3.
- [ ] 5.3 Proof 3 on the build, first call without a token. It measures the order of 1.2. Limits: those of 1.1, and no reply under 2 leads unless its packet holds fewer. Report the mean loss of leads. A missed limit stops the build, and the order comes back for a decision.
- [ ] 5.4 The same store, second call with the token that the first call really gave. Limit: the whole stance in 29 of 29, and no reply under 3 leads unless its packet holds fewer.
- [ ] 5.5 One case with an agenda that has rows in every part, a full stance and ten leads, at the default size. Limit: every row for today and overdue is there with its state and id; the other rows are counts only where an owed line needed the room.
- [ ] 5.6 One case with a selected approach that has a long contract, the three wishes and ten leads, at the default size. Limit: the approach and two leads whole, the third lead missing only where a wish needed its room, each wish whole or counted in `limits`. Report how many wishes arrive.
- [ ] 5.7 The read engines and the hooks: run the cases of 5.1 to 5.6 on the packets of each read engine and on any port of the fit, and the hook on the same packets. Limit: the same limits and equal replies from equal packets; for the hook, the order and the token of design decision 9.
- [ ] 5.8 Record for each proof its limit, its result and whether it was met, a missed one too. Keep the measured numbers out of the repository.
- [ ] 5.9 With a model, before the release: state the cost, then run the recorded chats whose text broke a wish, with the three wishes on the global profile, old and new, three draws each, scored blind. A chat is broken when any draw breaks a wish. Limits: new has at least two broken chats fewer than old, and in 3 of 3 draws of every chat of new the wishes are in the context of the chat that writes. If that gain is not shown, the release goes back for a decision. Report each chat, not an average. No release without it.

## 6. Delivery

- [ ] 6.1 Add the user note, regenerate the derived artifacts, and run the strict gate and the privacy gate; verify that each passes.
- [ ] 6.2 Synchronise the three capability deltas and archive the change in the delivery that ships it. If `surface-agreed-follow-ups-in-recall` was archived first, take its text and scenario on the agenda into this delta before that. If this change is archived first, put the new sentence on a cut reply into that change's block, or its archive drops it. The same holds for `type-units-with-several-categories`: its requirements that the compact reply keeps the definitions and each line's `categories` need the exception for a cut reply. And for `deliver-session-context-at-session-start`: whichever is archived second, its scenario "Parts give way in a fixed order" ends with the order of this change, and its lines on storing the returned token point to the rule of this change. Verify the strict gate again.

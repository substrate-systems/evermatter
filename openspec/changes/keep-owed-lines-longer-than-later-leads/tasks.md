# Tasks

The data of the proofs are 29 recorded look-ups of an invented person. "Old" is the version before this change on the same store. No proof needs a model.

## 0. The baseline

- [ ] 0.1 Run the recorded look-ups again on the old version with the positions block readable, for the small store and for a store whose stance is at its bound with a small profile that the messages touch; verify that every reply records its leads, its owed lines and its blocks, and that no reply calls positions unavailable. Every later comparison uses this run.

## 1. The cases of the fit

- [ ] 1.1 State as tests on the released packet: what is owed and what is not, the whole order of design decision 3 (one packet that holds every block, cut one step at a time), the order of putting back, and the refusal of a reply with only a stance; verify that they fail before the change.
- [ ] 1.2 State the reference of a lead as tests against `read_page`'s own resolver: a page with an id, a page without one, a page that moved, a restricted caller, two visible pages with one id, and a twin that the caller may not see; verify that each reference that a cut reply keeps opens the lead's page for that caller, and that the hidden twin changes nothing in the reply.
- [ ] 1.3 State the short wording as tests: one page, two pages, two pages in turn, a ref without a unit, the short framing, a reply that only the rewording makes fit, and a reply that fits as released; verify that they fail before the change, except the last.
- [ ] 1.4 State the token as tests: a whole reworded stance is held, one lost line or entry makes the block owed again, an `unchanged` profile entry that was left out stays held and is not named in `omitted`; verify that the last fails before the change.
- [ ] 1.5 State the agenda as tests: a packet with rows for today, overdue, awaited items, the next days and agreed follow-ups, beside a full stance and ten leads; verify that the rows for today and overdue stay with state and id before the second lead and any owed line, that the other rows become counts first, and that a skill of the turn never costs the agenda a row.

## 2. The fit

- [ ] 2.1 Word the owed blocks shortly before the first step, with the generation taken before; add the short framing beside the long one in `domain_profiles`; verify 1.3, and that the comparison of two engines' replies calls the two forms equal.
- [ ] 2.2 Put the order in `_STEPS`: the leads' second reference, the `unchanged` entries, the leads after the third, the agenda's other rows, the three parts of the owed lines, then the third and second lead; verify 1.1, 1.2 and 1.5 at every size from 500 to 8,000 characters in steps of 50, with escaped and non-Latin text.
- [ ] 2.3 Read half of the stance's bound and the leads whose reference opens in the seam that calls the fit; verify the first half against the bound's own count for lines of equal length, for one line longer than half, and for a vault with its own bound, and that a reply that fits costs no extra read.
- [ ] 2.4 Try the steps in their order instead of halving their range; verify the case of one short line at every size within 200 characters of the size at which it fits, and that the time of a cut reply stays within the present budget of the connector's last step.
- [ ] 2.5 Write `omitted_pages` in the Python engine where the stance's bound is applied, after the generation is taken, and keep it and the number in the default reply; verify a first page that fills the bound alone, two pages, more than three pages, that a restricted caller sees no page that it may not read, that the generation is the same with and without the field, and that a packet without the field gives the number alone.
- [ ] 2.6 Count and name what is missing: `stance.omitted`, `domain_profiles.omitted` and the sentence in `limits`, whole, short and absent by the form of the status, with `read_page` in place of the recall at the largest size; verify each number against the packet over the sizes of 2.2, for each cause alone and for both.
- [ ] 2.7 Keep the token's field for an `unchanged` entry and take it away for an owed one; verify 1.4 over three calls that each return the token.
- [ ] 2.8 Compare old and new over the sizes of 2.2 on every recorded look-up; verify that no size loses a first lead or a rule that the old version held, and that no size becomes a refusal.

## 3. The hooks

- [ ] 3.1 State the order of design decision 10 as a test of the session context at falling caps; verify that it fails before the change.
- [ ] 3.2 Move the stance directly before the profiles in `_SHED_ORDER` and correct its comment; verify 3.1, and that the hook's parity and packaging checks pass on every copy of the hook.
- [ ] 3.3 State the kept token as a test over two requests with a token that the service minted: the first session context cuts the stance, a second one cuts a profile, a third shows all; verify that before the change the second request answers `unchanged` for the block that was cut.
- [ ] 3.4 Take the field of a standing block that was not shown whole out of the token before the hook saves it, and keep the previous token when it cannot be decoded; verify 3.3, that the map stays `unchanged` on the second request, and that the names of the fields in the hook equal the service's.

## 4. The proofs

- [ ] 4.1 Arrival: the person's three wishes stand on the global profile. Limit: all three whole in every look-up that is asked without a token; asked again with the token, the stance is `unchanged` and no lead is lost.
- [ ] 4.2 Leads, small store with three stance lines. Limit: no reply under 4 leads unless its packet holds fewer, and a mean loss of leads of at most 25 % against 0.1.
- [ ] 4.3 A stance at its bound and a touched small profile, first call without a token. Limits: the profile whole in at least 25 of 29; the first half of the stance whole in 29 of 29; everything that is missing counted in `limits` in 29 of 29; no reply under 3 leads unless its packet holds fewer. Report the mean loss of leads. If the first run misses a limit, stop the build and bring the order of design decision 4 back for a decision. Do not change a limit after the run.
- [ ] 4.4 The same store, second call with the token of the first. Limit: the whole stance in 29 of 29.
- [ ] 4.5 One case with an agenda that has rows in every part, a full stance and ten leads, at the default size. Limit: every row for today and overdue is there with its state and id; the other rows are counts only where an owed line needed the room.
- [ ] 4.6 One case with a selected approach that has a long contract, the three wishes and ten leads, at the default size. Limit: the approach and three leads whole, each wish whole or counted in `limits`. Report how many wishes arrive.
- [ ] 4.7 The read engines and the hooks: run the cases of 4.1 to 4.6 on the packets of each read engine and on any port of the fit, and the hook on the same packets. Limit: the same limits and equal replies from equal packets; for the hook, the order and the token of design decision 10.
- [ ] 4.8 Record for each proof its limit, its result and whether it was met, a missed one too. Keep the measured numbers out of the repository.

## 5. Delivery

- [ ] 5.1 Add the user note, regenerate the derived artifacts, and run the strict gate and the privacy gate; verify that each passes.
- [ ] 5.2 Synchronise the three capability deltas and archive the change in the delivery that ships it; verify the strict gate again.

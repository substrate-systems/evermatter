## 1. The claim read

- [x] 1.1 Replace the yes-or-no claim look by the states of the claim, among them free, open, unknown, committed and saved; a failed read is none of them.
- [x] 1.2 Read again within the intake wait and the answer budget.

## 2. The answers

- [x] 2.1 Queue a save with an unread claim, and behind a queue one with an unknown claim, to run through that claim in its turn; give a running claim a receipt that settles through it; answer the others from the claim.
- [x] 2.2 Ask for the claim before each busy refusal: early receipt, answer budget, a store busy to the end, intake switched off, and an append to a file in the managed inventory.
- [x] 2.3 Judge the claim's age at the acceptance, run again after a stop before the commit, and free the key of a stored refusal.
- [x] 2.4 Tests for each scenario, with file and row saves.
- [x] 2.5 Say `committed: null` and keep no input when the queue cannot take a call whose claim is unread or unknown.
- [x] 2.6 Say `committed: null` in each answer about a save whose claim was not asked yet: the same call sent again, a give-up, and an ended login.
- [x] 2.7 Keep an unknown claim when the run that replaced it wrote nothing.
- [x] 2.8 Read a missed claim again for a short moment after a spent answer budget.

## 3. Delivery

- [ ] 3.1 Review, merge and release.
- [ ] 3.2 Archive.

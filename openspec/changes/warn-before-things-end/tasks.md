## 1. The journeys

- [x] 1.1 A case can name a day counted from the day of the run, in a turn, a check and a drawn file, and a journey can start with a plan.
- [x] 1.2 The four journeys and the two failed saves are written, and the journeys run on the last release.

## 2. Texts and rule

- [x] 2.1 The plan tools, `save_source`, the Planning reference, the engagement reference, the capture workflow and `_PLANNING_CAPTURE` carry the requirements on agents, with the plan's `due` field and the one exception to "Never invent a date".
- [x] 2.2 The Python and the Rust agenda mark the items to raise, respect a deferral, and cut the marked rows last. The parity test covers both.
- [x] 2.3 The prompt hook shows the marks and the rule, and the generated copies carry the new texts.
- [x] 2.4 The texts name one way to put an item off.
- [x] 2.5 A plan write that puts an item off adds the deferral field and its `follow_up` to a plan that names none, and the shipped example of a plan names them.

## 3. Proof

- [x] 3.1 Each journey has three draws on the last release and three on the change, in turn (run record `voucher-journeys-claude-code-j2-20261229`). Each failed save has three plays on the change (run `b3` in `admissions.jsonl`): the refused item passed all three, and the picture that cannot be saved passed two and failed one. The release kept no dated item, so its journeys stop at the first step; the extended journey was played twice there, because the third could show nothing else. The change kept, found and closed the voucher in every play.
- [x] 3.2 The condition for a longer warning in the agenda is decided from that result, and the decision is written here. Decision: no longer warning. One new conversation in Claude Code did not name the voucher. The item was marked and dated right, and the agent left it out. The date to act by was not the cause, and the next conversation gets the mark again.
- [x] 3.3 The put-off journey runs on the change, and the result is written here. Three draws on the last release and three on the change, in turn. On the change each put-off went into its field, the voucher kept its own day, and the conversation before the chosen day was silent. The item whose day had passed was raised in two conversations of three. In the third, the client asked recall for a reply too short for the marked rows, so the agenda gave only its counts. The release wrote one put-off of three as asked, and raised nothing.
- [ ] 3.4 After the release, someone who did not write the change plays the first journey with a new invented voucher in two real clients, and the result is written here.

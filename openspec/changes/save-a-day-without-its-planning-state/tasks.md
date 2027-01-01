## 1. The rule

- [x] 1.1 An add with a day leaves out the smallest set of planning values that refuses it, worked out by the checks of the save, in file plans and in store plans.
- [x] 1.2 The reply says what was left out and what it would need, in `planning_left_out` and in `user_summary`.
- [x] 1.3 The check before a save queues judges the item that the save stores.

## 2. Proof

- [x] 2.1 Tests cover the three calls, a parent that exists, a due day, and each kind of refusal that stays. One test compares the check before queueing with the save on every combination of the values.
- [ ] 2.2 After the release, a first call with a day and a planning state that does not fit is saved in a real client, and the date and the result are written here.

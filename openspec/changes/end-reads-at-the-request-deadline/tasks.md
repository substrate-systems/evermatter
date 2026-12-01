## 1. End a search's reads at the request deadline

- [x] 1.1 Stop the ranking query, the catalogue row fill and the wait for another request's fill at the deadline. Verify each ends the call with a retryable refusal whose budget names the stage.
- [x] 1.2 Stop the dataset value lane between reads at the deadline. Verify the reply says it is partial and the budget names the lane.
- [x] 1.3 Stop the reference check's census walk at the deadline. Verify the check withholds what it could not check and the reply says that time ran out.
- [x] 1.4 Skip the unit vector lane of a search already past its deadline, as the page vector lane is skipped. Verify the budget names the lane and the call ends at its deadline.
- [ ] 1.5 Run a passage search's catalogue reads within the request budget. Verify a passage search with a held catalogue read ends at its deadline.

## 2. Keep a cut result out of the result cache

- [x] 2.1 Store no result whose budget names a skipped or truncated stage, at page and unit level. Verify the same search on a fresh budget runs every stage and returns the full result.

## 3. Verify the released package

- [ ] 3.1 On the released package, hold one read of a search past a short request budget. Check that the call ends inside its budget and that its reply or refusal says so.

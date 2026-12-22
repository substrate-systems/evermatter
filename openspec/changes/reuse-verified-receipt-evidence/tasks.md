## 1. Reader and tests

- [x] 1.1 Add the reader that keeps verified files by their bytes, and move the lifecycle intents, the transition lookups, the recovery path and the drain's proof to it.
  - Proof: `tests/test_governance_receipts.py` covers each scenario of the delta.
- [x] 1.2 Keep the marker reader's attribute rule for closed files as an argument of the walk that only it passes.
  - Proof: `tests/test_governance_receipts.py` shows the unopened closed file, the changed one that is read again and the digest reader that refuses under equal attributes.
- [x] 1.3 Walk the history once in the background after a process that serves HTTP starts.
  - Proof: `tests/test_governance_receipts.py` shows the first delete that parses no closed file, the damaged file that the later delete still refuses, the delete beside the pass, the stop and the yield outside the writer lock.

- [x] 1.4 Keep no record of a verified file, so that a long history stays within the memory bound.
  - Proof: `tests/test_governance_receipts.py` shows, under a bound smaller than the history, the marker read that parses only the grown part and the replayed lookup that parses no file.

## 2. Acceptance

- [ ] 2.1 The acceptance run reports the first governed delete and recovery after a start apart from the second ones, and hides neither.

## 1. Generator

- [x] 1.1 `scripts/dump-tool-schemas.py` sets both pending digest fields while `refresh_required` is true and the fingerprint differs from the registered digest, and otherwise leaves the attestation unchanged.
- [x] 1.2 Running the generator on a stale pending digest restores the current fingerprint byte for byte; running it on a current one leaves the file unchanged.
- [x] 1.3 `docs/agent-guidance/worktrees.md` holds the merge procedure, including the `git show --remerge-diff` read.

## 2. Delivery

- [x] 2.1 Archive this change in the delivery that ships it, after the merge.

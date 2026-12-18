## 1. Owner backup waits for the running flight

- [x] 1.1 Let `run_now` wait a bounded time for a running flight, tell the CLI when the wait starts, and keep the immediate refusal for the scheduled cycle and the store-default migration. Proof: `tests/test_vault_backup.py` cases for a run that waits and then backs up, and for a scheduled cycle refused while a flight runs.

## 1. Keep a retained refusal on replay

- [x] 1.1 Store the replay generation with each retained refusal, with an additive index on scope, receipt and generation.
- [x] 1.2 Look up a retained refusal, read-only and bounded, before an unrecorded replay gets a fresh identity; keep the identity and report the refusal when one exists, and wait and look again when the lookup cannot answer in time.
- [x] 1.3 Test that a refusal survives a stop before the queue records it (`tests/test_write_intake.py::test_a_retained_refusal_survives_a_stop_before_the_queue_records_it`).

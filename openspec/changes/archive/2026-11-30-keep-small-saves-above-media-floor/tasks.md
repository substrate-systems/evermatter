## 1. Rule

- [x] 1.1 Add failing tests: a small evidence save between the floors, a 2 MiB upload between the floors, a small save below the hard floor, several small originals in one commit, a large page move, a large original's graph continuation, and invalid policy values.
- [x] 1.2 Apply the size rule in `UploadRoom._require_physical` and read both keys with the upload floor.
- [x] 1.3 Choose the floor by the largest single original in the commit reservation and the derivation drain, and by the stored size of the original in a graph continuation.
- [x] 1.4 Pass the artifact size to the publish-time `metered_chunks`.
- [x] 1.5 Fall back to the default, with one warning, for an invalid `small_save_bytes` or `small_save_floor_bytes`.
- [x] 1.6 Default the hard floor to the larger of 1 GiB and `max_temporary_bytes`.

## 2. Delivery

- [x] 2.1 Add the user note and run the scoped suites on Python 3.13 and 3.14.
- [x] 2.2 Run the strict OpenSpec gate, the privacy validator, ruff and the capabilities check.

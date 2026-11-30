## 1. Rule

- [x] 1.1 Add failing tests: a small evidence save between the floors, a 2 MiB upload between the floors, a small save below the hard floor, and a page move between the floors.
- [x] 1.2 Apply the size rule in `UploadRoom._require_physical` and read both keys with the upload floor.
- [x] 1.3 Keep a move's page bytes out of the size in the commit reservation and the derivation drain.
- [x] 1.4 Pass the artifact size to the publish-time `metered_chunks`.

## 2. Delivery

- [ ] 2.1 Add the user note and run the scoped suites on Python 3.13 and 3.14.
- [ ] 2.2 Run the strict OpenSpec gate, the privacy validator, ruff and the capabilities check.

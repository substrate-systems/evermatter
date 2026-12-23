## 1. The first line and the next step

- [x] 1.1 Name the slice before the candidates and keep a place for the first candidate. Proof: `tests/test_recall_summary.py`.
- [x] 1.2 Name the slice first in the `task_read` step while the reply holds a slice item, also after a cut and in the hook's copy. Proof: `tests/test_recall_summary.py`, `tests/test_recall_reply_fits.py`.

## 2. The description

- [x] 2.1 Leave headings, metadata rows and contact out of the prose a description is taken from. Proof: `tests/test_page_description.py`.
- [x] 2.2 Mark each row with what its description was made on, and make old ones again in background batches that go on after a stop, also after a change of the contact categories. Hold the last spellings while a registry file is broken. Proof: `tests/test_page_description.py`.

## 3. Closure

- [ ] 3.1 Archive this change once it has merged.

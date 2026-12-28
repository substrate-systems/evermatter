## 1. Hook and packaging

- [x] 1.1 Verify the Stop, finished helper output and proof records in public Grok Build source.
- [x] 1.2 Adapt the existing file check to Grok Build's local session store.
- [x] 1.3 Add source-shaped tests and document the plugin's check.
- [x] 1.4 Regenerate the hook copies and run the focused checks.
- [x] 1.5 Read the creation time where the client writes it, and give the tests' records the fields of the client's structs.
- [x] 1.6 Skip finished rows that are too long or no JSON, leave out every temporary folder, and count receipts of background commands and of commands that fail later.
- [x] 1.7 Pass over a row of another shape alone, stop waiting for a last row that a dead helper left, and leave one row in the hook's log when the check gives something up.

## 2. Released client

- [ ] 2.1 Verify the installed plugin on a released Grok Build with blocking and background helpers, including receipt visibility at Stop and access to the file list. The tests' Stop payload has the keys of one session with a helper on a released client. That session's store no longer exists, so it was not replayed through the hook, and this task needs a new session.
- [ ] 2.2 Then announce the check in a user note, the README and the guides.

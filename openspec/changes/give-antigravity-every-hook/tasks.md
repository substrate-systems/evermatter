## 1. Messages and starts

- [ ] 1.1 Record payloads and transcript rows of the real client with invented content, as test data.
- [ ] 1.2 `evermatter_antigravity.py`: the reply format, a person's message (decision 2), the start text and a shortened conversation (decision 3). Tests first.
- [ ] 1.3 Register both events in `_write_antigravity_hooks`, started from compiled code. Correct the comments that say the client has no such event.
- [ ] 1.4 `install-hook --client antigravity`, with check and removal (decision 7).

## 2. End of a turn

- [ ] 2.1 The transcript reader (decision 5), with a test for calls and results that do not match.
- [ ] 2.2 The reminder after a landing and the length rule use it.
- [ ] 2.3 The file check uses it (decision 6).

## 3. Update and documents

- [ ] 3.1 The notice about an old plugin (decision 8).
- [ ] 3.2 The guide and the edition's readme: the one-line install, what the hooks do, what they cannot do. One user note.

## 4. Proof and delivery

- [ ] 4.1 The client test of decision 9 passes on the installed client.
- [ ] 4.2 Strict gate, public-artifact gate, the changed test modules, and a blind review with a second pass for credentials.
- [ ] 4.3 After the release, install the published plugin and run the client test on it.
- [ ] 4.4 The live run on the real model, once the account has quota. Decide decision 4 by its result.
- [ ] 4.5 The Antigravity App: the same message, start and end of a turn.

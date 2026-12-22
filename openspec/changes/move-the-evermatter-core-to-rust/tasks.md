## 1. Scope and latency classes

- [ ] 1.1 Give every public command one latency class in `request_latency_contract.json`, and add the test that fails for a command without one.
  - Proof: `tests/test_request_latency_contract.py` passes, and it fails when a command is taken out of both rows.
- [ ] 1.2 Record in `move-store-writer-out-of-process` which decisions D5 replaces.
  - Proof: its proposal names this change and the three decisions.

## 2. Pieces

Each task closes when its piece's own change archives. That change holds the piece's tasks and proof.

- [ ] 2.1 The gate against regressions (`keep-core-commands-under-their-bar`).
- [ ] 2.2 Reads 1 to 3 (`serve-core-reads-from-a-rust-engine`).
- [ ] 2.3 The writer design, checked by an independent critic (`move-store-writer-out-of-process`).
- [ ] 2.4 Writes 1.
- [ ] 2.5 Reads 4.
- [ ] 2.6 Writes 2.
- [ ] 2.7 The ancillary commands.
- [ ] 2.8 The protocol.
- [ ] 2.9 Retirement of Python's core paths, after the owner's approval.

## 3. Closure

- [ ] 3.1 On the installed service, every command in `programme-public-warm` meets its row over one window, on Linux and on Windows.
  - Proof: a private report names the release and the window for each command.
- [ ] 3.2 Archive this change with `openspec archive`. Run the strict gate before and after.

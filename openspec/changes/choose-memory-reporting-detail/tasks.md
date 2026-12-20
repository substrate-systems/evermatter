## 1. Owner setting

- [x] Add view, change, and reset to `memory_settings` using the existing identity storage and stale-write checks.
- [x] Cover the default, invalid input, unreadable state, change, reset, and identity isolation in settings and MCP results.

## 2. Context and reports

- [x] Attach the bounded instruction to agent-visible outcomes. Update the shared narration rule and its shipped instruction.
- [x] Cover direct saves, refusals, pending results, compact output, the minimum context budget, and a cross-client reset in an existing session.
- [x] Reserve the serialized field in existing output limits. Check final MCP bytes for a full Records page and a full row fragment.
- [x] Add a user note.

## 3. Proof and delivery

- [ ] Replay matched success and uncertain-save cases on a Claude Code subscription, with hooks and with MCP alone. Use one draw per case during iteration and no metered spend. Verify the same outcome and next step at both levels, with the supplied public diagnostic present in technical mode and its technical label absent in plain mode.
- [ ] Run scoped tests on the laptop, get an independent review, merge, and confirm the ordinary release.
- [ ] Read the installed preference without changing it, verify the released change and reset in a disposable vault, and archive this change.

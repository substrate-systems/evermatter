## 1. The hooks follow the saved level

- [x] 1.1 Add the `hook_cadence` block (level and source) to every answer to the retrieve hook's own session fetch, when the level is a saved preference.
- [x] 1.2 Store the level in the prompt hook; resolve environment, stored level, machine config, default in both hooks through one shared reader that refuses a record older than one day; under a stored `off`, ask at most once every five minutes.
- [x] 1.3 Make the engagement block's hook-cadence statement say which hooks receive the saved level.
- [x] 1.4 Prove the order of resolution with the real hook scripts, and pin the hooks' header and sources to the server's.
- [x] 1.5 Send a block with no level when no saved level is in force, and drop the stored level in the hook.

## 2. Settings view

- [x] 2.1 Show whether each derived setting follows involvement, and what each involvement choice changes, from `CONTRACTS` and `derive_envelope`.

## 3. Delivery

- [x] 3.1 Regenerate the hook copies and the other derived artifacts; add the user note.
- [x] 3.2 After release and upgrade, confirm on an installed client in MCP activation mode that the hooks resolve the saved level. Evidence: on 2026-12-14, the installed v0.242.0 Claude Code hooks in MCP activation mode, with an empty hook home, no override and a machine config of `light`, timed out on the first prompt, logged `session=cadence` on the second, and both hooks then resolved the saved `maximal` from `preference:context`.

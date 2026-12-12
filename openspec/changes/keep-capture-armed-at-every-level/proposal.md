## Why

A person sets one involvement level, and the level is meant to change the whole system. The saved level did not reach the client hooks. The capture and retrieve nudge hooks resolved their level from the operator environment and the machine config file only, so a person whose saved level is `maximal` ran their hooks at the coding default, `balanced`. The settings view also did not show which settings follow the involvement level and which the person set.

## What Changes

- A retrieve hook installed in MCP activation mode receives the saved level in every answer to its own session fetch. The shipped plugin and an install with no options run reminder mode, which makes no fetch, so their hooks keep resolving from the environment and the machine config.
- Both hooks use the received level after the operator environment and before the machine config. They read it through one shared reader that ignores a record older than one day.
- When no saved level is in force, the hooks drop the level they stored. Under a saved `off`, the hook asks at most once every five minutes.
- The hook-cadence statement in the engagement block says which hooks receive the saved level.
- `memory_settings` shows whether each derived setting follows involvement, and what each involvement choice changes.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `agent-prominence-control`:
  - the hooks follow the saved level through their own session fetch;
  - the hooks drop a stored level when none is saved;
  - the hook-cadence statement reports which hooks receive the saved level.
- `command-surface`: `memory_settings` shows what follows involvement.

## Impact

- **Code.** The changes are in these files:
  - `src/evermatter/hook_cadence_carrier.py`, which is new;
  - `src/evermatter/capture_carrier.py`, `commands.py`, `server_rest.py`, `prominence.py` and `memory_settings.py`;
  - both client hooks and their shared state module under `src/evermatter/_hooks/`, with their generated copies.
- **Who it affects.** People who saved a level and run the hooks in MCP activation mode. Their hooks now run at the level saved by the identity that their hook lane signs in as.
- **Not in this change.** The capture rule's text is unchanged. A replay with invented content did not reproduce the miss on `main`, so a rule change waits for a case that does.

## Context

A person saves an involvement level through `memory_settings`, and the server stores it per identity. The capture and retrieve nudge hooks run on the client machine as standalone scripts. Before this change they resolved their level from the operator environment and the machine config file only. A person whose saved level is `maximal` therefore ran their hooks at the coding default, `balanced`, and the settings view did not show which settings follow the involvement level.

## Goals / Non-Goals

**Goals:**
- The hooks run at the saved level wherever they can reach the service.
- `memory_settings` shows what follows each involvement choice.

**Non-Goals:**
- Changing what the capture rule keeps. A separate change handles the rule's exclusion of "momentary reactions" once a replay reproduces that miss on `main`.
- Reaching hooks that make no session fetch. Reminder mode, which the shipped plugin uses, keeps its environment and config resolution.

## Decisions

### D1. The saved level rides the retrieve hook's own session fetch into the hook state

In native MCP activation mode the prompt hook already makes one bounded `recall_context` session fetch per prompt over its credentialed lane. The server resolves the level for that request anyway, because it builds `capture_policy` from it.

That fetch sends the header `x-evermatter-hook-session: 1`. The server reads it only at its REST door. When the request resolves in the coding context and the level comes from a saved preference (`preference:context` or `preference`), the packet gains `hook_cadence: {level, source}`. When no saved level is in force (source `config` or `default`), the block carries `source: "none"` and no level. An agent's own recall, which cannot send the header, gets no block. Neither does the conversation context, an operator environment on the server (`env`) or an unreadable record (`preference:unavailable`): neither of the last two proves that the person cleared their level.

The block rides every hook session fetch. It is not deduplicated by the continuity token, because the hooks store one level per hook home, which every session on the machine shares, while a token belongs to one session. The block is a few dozen characters.

The marker is a header, not a body field. The REST door refuses an undeclared body field, so a body field would break a service older than the plugin. An older service ignores the header. A test pins the hooks' copies of the header, the saved sources and the `none` marker to the server's constants, because the hook scripts cannot import the package.

The prompt hook writes `{level, source, received_at}` into its hook home on the prompt thread. Both hooks read it through one reader in the state module they already share (`evermatter_continuation_checkpoint.stored_hook_cadence`), which refuses a record older than one day: only a hook in MCP activation mode renews it, so a hook that left that mode stops following a stale level. Both hooks then resolve their level in this order:

1. The environment.
2. The stored saved level.
3. The machine config.
4. The default.

A slow or failed fetch leaves the stored level in force. A `none` block drops it. When the stored level is `off`, the prompt hook injects nothing and asks for the level at most once every five minutes (`_OFF_REFRESH_SECONDS`), so a later change away from `off` arrives without a fetch on every prompt. That fetch keeps no activation token or map state, because a discarded fetch must not mark the map as shown. The Stop hook makes no network call.

*Rejected:* a REST read in the Stop hook. It adds a call to every Stop on a loaded host. Also rejected: mirroring the saved level into the machine config file. The server writes its own machine's file, which is the client's file only when the two are the same machine.

*Known limits:*

- A hook installed without MCP activation mode makes no session fetch, so a saved level does not reach it. The shipped plugin does not set that mode; an install chooses it.
- A hook whose level resolves to `off` without a stored level never fetches.
- The stored level is one file per hook home. Two sessions on one machine signed in as different identities overwrite each other's level; each identity's next fetch writes its own again.

### D2. The settings view shows provenance

`envelope.resolved()` already reports, for each derived setting, whether it is `derived`, `override` or `fixed`. `memory_settings._settings_view` passes that through as `follows: "involvement"`, `"your setting"` or `"fixed"`. Each involvement choice lists what it changes, built from `CONTRACTS[level].summary` and `derive_envelope(level)` through the existing meaning tables, for the settings that currently follow involvement. No meaning is written twice.

### D3. The hook-cadence statement tells the truth

The engagement block keeps a hook-cadence statement for the coding context. It says what the hooks read: the environment, then the saved level for hooks in MCP activation mode, then the machine config. The command-line route sets the machine config, which a saved level outranks. The statement sits in the bootstrap core, a few bytes under its 15,000-byte ceiling, so it stays one short line.

## Risks / Trade-offs

- **Hooks at a higher level do more.** A person whose saved level is `maximal` now gets the `maximal` Stop hook, which blocks a long reply that wrote nothing, at most once a minute per session. That is the level they chose.
- **Hook cost.** The retrieve hook already fetched on every prompt in MCP mode; the block adds a few dozen characters. Under a saved `off` the hook makes one fetch every five minutes at most, where it made none before.
- **Old debt, not changed here.** Each hook loads its shared state module per call (`_state_core()`), with no memo.

## Proof

1. Scoped tests run the real hook scripts against a loopback service and prove:
   - the resolution order;
   - a cleared saved level;
   - a stale record;
   - the `off` window, including an answer without a block;
   - the header and sources pinned to the server's constants.
2. Tests through the REST door prove every hook fetch is told the level whatever its session token holds, and that an agent's own recall is never told it.
3. The settings view is tested for `follows` and `choice_effects`, including a setting the person set and a reset.
4. After release, an installed client in MCP activation mode resolves the saved level (task 3.2).

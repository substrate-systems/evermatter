# Proposal

## Why

A prompt hook can reach the service and still miss every saved involvement change.
The service builds the entire session context before it answers.
If that work exceeds the prompt deadline, both hooks keep using an older level or the machine setting.

## What Changes

- Let a native MCP prompt hook request the saved level alone on an eligible retry after a timeout.
- Use the same small reply for an existing refresh under a saved Off.
- Keep the prompt deadline, the pause after consecutive timeouts and the single request per eligible prompt.
- Keep the last valid choice on failure. A successful answer can also report that the person cleared the choice.

## Capabilities

### New Capabilities

### Modified Capabilities

- `retrieve-inject-hook` can recover the saved involvement level during a slow session.

## Impact

The retrieve hook and REST recall handler share a small optional response.
Only a hook that asks for it can receive it.
The normal session request remains the default.
The change adds no tool, model call, background job or request from the Stop hook.
An older service can still answer with full context.

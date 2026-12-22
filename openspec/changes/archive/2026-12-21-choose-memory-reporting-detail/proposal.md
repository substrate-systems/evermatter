## Why

People want different levels of detail when their assistant reports what Evermatter did. The assistant should default to plain language and follow the owner's choice across clients.

## What Changes

- Let the owner view, change, and reset one preference for how the assistant talks about Evermatter.
- Give agents the current preference with the outcome they are about to report, including in clients that use only MCP.
- Report failed, uncertain, and unfinished actions at either level.

## Capabilities

### New Capabilities

- `memory-reporting`: Owner control of the detail in an assistant's reports about Evermatter.

### Modified Capabilities

## Impact

The change extends `memory_settings`, the shared agent result format, and the reporting guidance. The connected agent still writes the reply. The service runs no additional model.

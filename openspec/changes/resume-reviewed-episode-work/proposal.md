## Why

A recap can tell an assistant what remains. Only the episode journal and the writers' receipts can show which changes already landed after an interruption.

## What Changes

- Make resume available without operator setup. Keep the existing authority checks, input review and receipt reconciliation.
- Move the typed operations requirement from the open `close-memory-loop` change so this change can ship independently.

## Capabilities

### New Capabilities

- `episode-compilation` covers resuming reviewed steps through the existing episode command.

## Impact

Callers can finish work they already have permission to apply. Saving a recap does not run any steps. Stored data and command availability by profile stay the same.

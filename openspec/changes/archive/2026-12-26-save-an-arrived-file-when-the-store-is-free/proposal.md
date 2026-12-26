## Why

A file can arrive in full while the store is busy. A one-request upload then needs another call before its hold expires. An upload in parts already waits for the store and resumes after a restart.

The one-step upload change requires a manual remedy for every refused Source save. A session can now keep a refused file until an automatic retry or a verified handoff for redemption.

## What Changes

- Admit the complete Source or Evidence file before attempting the save on its ticket. Use the same session lock on arrival, on a timer and after a restart.
- Repeat an interrupted call under its original key. Never replace an unknown claim automatically. Let the sender cancel the waiting copy by its status name.
- Tell the sender and anyone checking the upload when automatic retries end. Keep the existing way to save the file if the service cannot take over.

## Capabilities

### Modified Capabilities

- `client-artifact-preservation` covers the reply, the retry and the fallback for both kinds of file.

## Impact

The personal server and Cloud cell share the ticket receiver. The upload session alone retries for up to 23 hours. A personal server rechecks the issuing login. A Cloud cell checks its stored binding and current access. Each login has a separate limit for files that have already arrived.

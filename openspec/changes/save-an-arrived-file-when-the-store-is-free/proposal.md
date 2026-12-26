## Why

A file can arrive in full while the store is busy. A one-request upload then needs another call before its hold expires. An upload in parts already waits for the store and resumes after a restart.

The one-step upload change requires a manual remedy for every refused Source save. This change replaces that rule only when an upload session takes over the save.

## What Changes

- Give the same retry to a complete Source or Evidence upload when its ticket carries the save and the refusal is temporary.
- Tell the sender and anyone checking the upload when automatic retries end. Keep the existing way to save the file if the service cannot take over.

## Capabilities

### Modified Capabilities

- `client-artifact-preservation` covers the reply, the retry and the fallback for both kinds of file.

## Impact

The personal server and Cloud cell share the ticket receiver. The upload session alone retries for up to 24 hours. A personal server rechecks the issuing login. A Cloud cell checks its stored binding and current access. Each login has a separate limit for files that have already arrived.

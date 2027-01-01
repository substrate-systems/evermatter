## Why

A person can approve a sign-in for reading only. Every save from it is refused. Its first recall reply still
carries the rules for saving: `capture_policy`, and `capture_scopes` when a domain saves less than the rest.
That text takes room in the reply from the saved pages and lines the turn needs, and it asks the agent for
something that it cannot do.

## What Changes

- A recall reply to a sign-in that may only read carries neither block, in no form.
- The reply's `omitted` list does not name them, because nothing that the caller can use was left out.
- Every other caller gets what it gets today.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `context-activation`: an exception for a sign-in that may only read.

## Impact

`capture_carrier` decides it in the one place that builds both blocks, so the compact reply, the full reply
and the hook read the same decision. The condition is the one that refuses the save
(`principal.sign_in_allows_writes`), so the two cannot disagree.

# Add an optional recall library interface

## Why

A self-hosted service has no interface through which a local library can order the pages of a task context.

## What Changes

- The setting `EVERMATTER_RECALL_LIBRARY` names a shared library on the service's own machine. Without it nothing changes.
- A recall with full access to the vault gives the library its request, the pages it found and the vault's collections. The library answers with an ordered list of them.
- Access is settled before the call and each page is still read and checked by the recall. A late or unusable answer keeps the recall's own pages.

## Capabilities

### Modified Capabilities

- `context-activation`: a named library can order the pages of the task context.

## Impact

- Code: `recall_library.py` (new), one call in `working_set.task_candidates`, one line in `read_engine_settings.py`, so that Python answers a recall that uses a library.
- No change to a tool's schema, a stored page or an index.
- The library runs in the service with the owner's rights. So the file and its folder must belong to the service's user or to root, and nobody else may write them.

## Why

A caller can see an empty list and a count of zero when the audit timed out before it checked anything. The next request can spend its entire allowance on the same scan. An owner needs to distinguish an unfinished check from a clean one and see when the service last counted the whole set.

## What changes

- Report unknown totals for an incomplete audit. Keep findings from checks that finished.
- Let the serving review worker finish a default audit in the background on demand. Retain the counts of the last full pass with their date. Keep the current request and the earlier measurement separate.
- Keep the existing request deadline and owner restrictions. Make no changes to vault content.

## Capabilities

### Modified Capabilities

- `action-first-audit` adds dated counts for a complete default audit and makes missing measurements explicit.

## Impact

The audit response, the serving review worker and private derived state change. Callers must accept a null actionable count when coverage is incomplete. Background work can consume a full scan and yields to foreground requests.

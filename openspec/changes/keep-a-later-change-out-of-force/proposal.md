## Why

A change saved ahead of its day was served as the rule in force, and today's rule as replaced. An agent could then act on a rule that does not hold yet.

## What Changes

- A unit with a later `as_of` replaces nothing that holds, and is served marked as not yet in force, beside the rule it will replace.
- A change whose `until` has passed no longer keeps the earlier unit replaced, unless a later unit replaced the change in turn.
- A planned change that was itself replaced from an earlier day never holds, and the rule that it was to replace is served marked as not confirmed in force.
- `as_of` and `until` are read on the owner's day, the server's where no time zone is set, and once for a request.
- A replacement that is saved without a start, for a change that is still to come, is saved with today as its start.

## Capabilities

### Modified Capabilities

- `context-activation`: when a unit replacement takes effect.
- `semantic-write-contract`: a replacement may state when it ends, and the replacement of a planned change states when it starts.

## Impact

Same-page and cross-page unit replacements in both read engines. No stored page changes. A page replaced through `superseded_by` has no start date and is unchanged.

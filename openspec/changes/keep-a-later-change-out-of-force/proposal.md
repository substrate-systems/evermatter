## Why

A change saved ahead of its day was served as the rule in force, and today's rule as replaced. An agent could then act on a rule that does not hold yet.

## What Changes

- A unit with a later `as_of` replaces nothing that holds, and is served marked as not yet in force, beside the rule it will replace.
- A change whose `until` has passed no longer keeps the earlier unit replaced, unless a later unit replaced the change in turn.
- `as_of` and `until` are read on the owner's day, the server's where no time zone is set.

## Capabilities

### Modified Capabilities

- `context-activation`: when a unit replacement takes effect.
- `semantic-write-contract`: a replacement may state when it ends.

## Impact

Same-page and cross-page unit replacements in both read engines. No stored page changes. A page replaced through `superseded_by` has no start date and is unchanged.

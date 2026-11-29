# Keep directly touched profiles in recall

## Why

A turn can touch two sibling domains. Recall can spend the profile budget on the first domain's parent before it considers the second domain. The second profile then appears only as a pointer, even when both directly touched profiles fit together.

## What Changes

- For callers with unrestricted source access, give directly touched domains the profile budget in their existing selection order.
- Consider inherited domains after the direct profiles. Keep their existing relative order and include each domain once.

## Capabilities

### Modified Capabilities

- `domain-profiles` fits directly touched profiles before inherited profiles.

## Impact

The profile block changes its order under the existing character budget for callers with unrestricted source access. The fitter uses the same admitted domains and preserves pointers to profiles it cannot fit.

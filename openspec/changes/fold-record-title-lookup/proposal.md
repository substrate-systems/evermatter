# Match Records titles regardless of case and spacing

## Why

The Records title lookup matches a stored title only character for character. A caller who types "the glass harbor", or adds a second space, misses a work stored as "The Glass Harbor". The reply then says that no collection holds the work. People rarely type a title with its exact capitals and spacing, so the lookup fails for the most common input.

## What Changes

- Title lookup matches a title regardless of letter case and runs of whitespace. Each match still returns the title as stored.
- A collection declares only `title_lookup`. The store derives a folded index on the title field. A separate one-field index on the title is no longer required.
- The store rebuilds the projection of an existing title-declared collection when the plan derived from its manifest changes. Until that rebuild finishes, the collection counts as not yet set up, and the lookup still answers for every other collection.

## Capabilities

### Modified Capabilities

- `records`: Title lookup folds letter case and whitespace, and the store maintains the folded index for every title-declared collection.

## Impact

The title lookup, the projection plan for title-declared collections, and the manifest rule for `title_lookup` change. Ordinary Records queries keep byte-exact equality. Existing title-declared collections rebuild their projection once after the release.

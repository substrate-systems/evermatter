# Match Records titles regardless of case and spacing

## Why

The Records title lookup matches a stored title only character for character. A caller who types "the glass harbor", or adds a second space, misses a work stored as "The Glass Harbor". The reply then says that no collection holds the work. People rarely type a title with its exact capitals and spacing, so the lookup fails for the most common input.

## What Changes

- Title lookup matches a title regardless of letter case and runs of whitespace. Each match still returns the title as stored.
- A collection declares only `title_lookup`. The store derives a folded index on the title field. A separate one-field index on the title is no longer required.
- The store builds the folded index for each existing title-declared collection once, in the background. While it builds, the lookup reports that collection as being prepared and asks the caller to retry. A build that fails reports its cause and the change that clears it.
- Two releases deliver the change. The first ships the fold machinery unused, so that a later downgrade to it stays readable. The second builds the indexes and switches the lookup over.

## Capabilities

### Modified Capabilities

- `records`: Title lookup folds letter case and whitespace, and the store maintains the folded index for every title-declared collection.

## Impact

The title lookup, the projection plan of title-declared collections and the manifest rule for `title_lookup` change. Ordinary Records queries keep exact equality. After the second release, a store with title-declared collections cannot go back to v0.214.0 or earlier without losing access to those collections.

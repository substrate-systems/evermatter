## Why

Free graphics memory cannot tell which application needs the card. A background probe could change the saved mode and delay CPU upkeep even on an idle desktop.

## What Changes

- Remove automatic mode changes and the GPU check before upkeep. Retire the proposed pressure detector.
- Keep manual mode selection, GPU admission for individual jobs and the existing limits on background work.

## Capabilities

### Modified Capabilities

- `resource-governance` removes automatic quiet mode.

## Impact

Existing settings for automatic switching have no effect. An installation last set to quiet stays quiet until its operator selects another mode.

# Keep passage vectors on disk

## Why

Each vault keeps a copy of every passage vector in the read engine. That leaves less room for other vaults and can send searches back to Python.

## What Changes

- Keep a small code per passage and read full vectors for the strongest candidates.
- Test this in isolation, off by default. Python answers if the engine cannot prove the same result.

## Capabilities

### Modified Capabilities

- `find-recall-efficiency` gains rules for selecting passages in the read engine.

## Impact

Search and recall keep their interfaces. The first step changes no route, writer, database format or Python backend.

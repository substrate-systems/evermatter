# Proposal

## Why

A correction of a stored Source read every raw page and card, so one outdated card anywhere refused every correction with words that said nothing true or useful. A correction now decides from the Source's own page and the cards that can bind it. The specification does not state that rule, the refusals that follow from it, or who counts as another holder of a Source's identity.

## What Changes

- A correction is refused for the Source's own card and never for a card of another page.
- Three refusals are stated: `SOURCE_CARD_OUTDATED`, `SOURCE_LOOKUP_INCOMPLETE` and `SOURCE_ID_SHARED`.
- A successor that a person archived still answers for the Source that it replaced.
- A Markdown original that no longer matches its card answers `SOURCE_CARD_OUTDATED`; a binary original keeps `SOURCE_ORIGINAL_CHANGED`.
- The rules on the fields that a metadata-only correction carries over move, unchanged, into two requirements of their own.

## Alternatives

- Add archived pages to the identity index. Rejected: the index holds the pages that the scan rule admits, and every other reader of it would then have to leave the archived ones out.

## Capabilities

### Modified Capabilities

- `durable-source-capture`: what a correction reads, what it refuses, and where a successor is looked for.

## Impact

- `source_corrections.py`, `source_capture.py` and `client_artifacts.py`. The tests are in `tests/test_source_correction_reads.py`.
- No stored card is rewritten, and identity lookup for a new capture is unchanged.

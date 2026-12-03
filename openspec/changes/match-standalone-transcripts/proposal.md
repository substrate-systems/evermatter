# Match standalone transcripts to recordings

## Why

A transcript may arrive separately from its recording. The owner should be able to keep both, review a likely match, and use the transcript they already have.

## What Changes

- File standalone SubRip, WebVTT and explicitly identified plain-text media transcripts as Sources. Keep their original bytes and show the readable text.
- Register further audio, video and image extensions when the existing decoders prove support.
- Offer a review item when an admitted, bounded comparison finds a likely match. The owner or an authorised agent confirms it.
- Use a confirmed whole-recording transcript through a governed reference. A completed transcript or an explicit speech request keeps priority.

The comparison is optional and off by default. It uses the existing instrument role to report a bounded label for an input pair. Unavailable comparison leaves ordinary filing and media processing available.

## Capabilities

### New Capabilities

- `standalone-media-transcripts` covers transcript intake, reviewable matching and governed attachment to a recording.

### Modified Capabilities

The existing attachment, media processing and review surfaces provide the intake, processing and decision paths.

## Impact

This change adds a timed-text reader, source and relation registry entries, a bounded upkeep family, and a typed acceptance through the existing review command.

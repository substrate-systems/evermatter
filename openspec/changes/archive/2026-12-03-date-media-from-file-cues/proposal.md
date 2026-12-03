## Why

Date search uses the vault-entry day for some pictures even when the original records when the picture was taken. Some names state a save day that can serve as a labelled fallback.

## What Changes

- Read original image dates from GPS, XMP and IPTC when EXIF original time is absent.
- Read registered timestamp names using the maker's clock basis.
- Keep registered save days as a distinct fallback. Preserve the precision that each source states.
- Include these dates in the existing capture recovery preview and indexed date search.

## Capabilities

### Modified Capabilities

- `media-capture-metadata`: Accept more sources of file evidence and rank a saved day ahead of the vault-entry day.

## Impact

Image and video ingest, re-extraction, owner capture recovery and structured date search use the same capture fields. Existing media can pick up these cues through the normal owner preview and write.

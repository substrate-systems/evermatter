## Why

Capture binds each original to its SHA-256 and size, and download re-verifies held bytes. After that, fidelity leaks on the way to an agent:

- A view omits the original's hash, is always JPEG at a fixed quality, and a region at original resolution is shrunk to fit.
- Rotation follows the file's EXIF only, and there are no tiles for a client that cannot take a whole image.
- `download_files` returns a link or command, plus a native resource (a URI the client reads) for an original up to a small size bound.
- Timed transcripts link text to time, but nothing links a text to a region of an image, and OCR drops its word boxes.
- Some connections have not listed `media.image`, so the agent never learns it can look at a photo.

The rule is: preserve exact original bytes, verified by hashes; a derivative never replaces an original.

## What Changes

- `media.image` gains `rotate`, `tile` and exact PNG at original scale. Every view names the original's SHA-256, its source box, its scale (never above 1) and whether it is lossy. Tile size follows the client class.
- The download grant gains optional `region`, `rotation` and `tile` keys. `/download` serves them as PNG at scale 1.
- `download_files` keeps its existing delivery of an original up to the native size bound; this change adds no inline delivery beyond it.
- A saved derivative has its own filing. It cites a bound, readable original through the registered `derived_from` relation. The render verdict stays private.
- Readings: region-linked transcription with confidence, alternatives, reader and revisions, independent of any one model.
- Per-connection discovery names a verified client binding whose tool list is older than what the server serves.

## Capabilities

New: `original-fidelity`, `media-readings`. The shrink-to-fit rule of `show-preserved-images-to-agents` is narrowed in place, in that active change, for `max_side: "original"` (task 0.1). No new dependency, spend or authority.

## Non-goals

- The audio-excerpt `range` key of the download grant, owned by `serve-media-moments`.
- Derivative links on Cloud cells, which issue no bearer links.
- Live validation on a real original and a real client, which follows a release that carries this change.

# Proposal

## Why

One pending write whose bytes cannot be hydrated can disable every ordinary recall request, even when the persistent indexes remain usable.
Pending index work must reduce coverage honestly while the service repairs it, without making unrelated knowledge unavailable.
A large import makes more pages wait than one request can hydrate. Every waiting page is then hidden, also a page whose exact text the word index already holds, so an imported folder stays unfindable until the slowest index is done.

## What Changes

- Replace whole-request refusal for healthy, incomplete pending work with path-scoped suppression and an explicit coverage warning.
- Keep proven pending pages available, and suppress persistent evidence for every pending identity that nothing proves.
- Serve a waiting page from the word index when the index provably holds exactly the text of the page's newest save. Its evidence in every other index stays suppressed.
- Write the row of a filed page soon after filing missed the index's write barrier, also after the last batch of an import, and the row of a Source that filing changed again.
- Retain one admitted catalogue during selection so ordinary publication cannot cancel a coherent read.
- Treat the hydration limit as a body limit; use the existing custody rows for a complete path footprint during larger bursts.
- Recover ready and stranded custody through the existing bounded service worker, including paths superseded outside governed writes.
- Preserve current policy, access, tombstone, catalogue identity, and exact publication checks.
- Omit uncertain optional citations and pointer origins while preserving admitted material and mandatory custody checks.
- Keep malformed or unreadable authoritative state distinct from ordinary index lag.
- Reuse the programme's shared live recall canary and release gate. This change adds no scheduler or synthetic production writes.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `recall-read-path`: Keep unaffected recall available during pending hydration failure and recover custody without manual maintenance.
- `live-index-freshness`: Rows stay writable and searchable while the stored checkpoint stands still, and a filed page whose row is owed gets it from the next worker pass.

## Impact

The change affects pending snapshots, catalogue selection, recall and reference overlays, derived worker recovery, and their integration checks.
It changes the ordinary recall contract that currently requires a complete pending overlay before any catalogue read.
It adds no model, external service, canonical data rewrite, or runtime flag.
Serving a waiting page adds no table and changes no stored file or format, so the previous version is the undo.
Three related repairs are postponed, each with the condition that starts it: an incremental catch-up, one check for each batch, and reuse of computed vectors in file mode (design, "Later parts").
Existing optional heavy capabilities keep their current defaults and failure behavior.
The shared canary and managed release remain programme dependencies; installation must verify real recall under natural concurrent traffic.

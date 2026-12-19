# Proposal

## Why

A Cloud user who saves a video link gets a citation without the words the video contains. A caption supplier can return those words and the public discussion without a media download.

## What changes

- Add a Cloud route for YouTube details and existing captions. Use the same Source and part states as a personal save.
- Fetch comments or replies when the person or the agent requests them. Each discussion states its coverage.
- Reuse public parts already fetched for another Cloud request. Keep the public data separate from account activity.
- Bound paid calls with a monthly allowance per billing account, a fleet ceiling and a balance floor.
- Ship with an empty list of enabled cells. A disabled cell can still file a link.

## Capabilities

### Modified Capabilities

- `link-acquisition` gains the disabled-by-default supplier route, part reuse, allowance accounting and a link-only fallback.

## Impact

The artifact broker owns the supplier connection, its credit ledger and the shared store. The cell still owns each Source, its discussion and its access rules. The Cloud platform owns eligibility and allowance configuration.

Reuse the canonical address and part model from `ingest-media-links` and the request contract from `choose-video-text-parts`. The Substrate gateway issues a distinct grant for the supplier route. Reuse the earlier supplier branch's broker boundary and loopback evidence. Search, additional platforms, media files, speech recognition and supplier activation have their own decisions. This change carries no purchase or activation.

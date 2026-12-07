# Proposal

## Why

After `acquire-sources-from-links`, a YouTube link saved on Evermatter Cloud keeps only the link. The person loses what the video says unless they find and upload the file themselves. Most YouTube videos have captions, written by the uploader or made automatically by YouTube. Those captions are the video's spoken text, with timings.

Evermatter's servers do not download video or audio from social platforms, and Evermatter does not fetch youtube.com itself. A transcript vendor returns a video's existing captions through an HTTP API.

## What Changes

- A new route `captions-vendor` joins the closed route set. YouTube gets its own host row on that route, `on` in the `hosted` column and `link-only` elsewhere. On Cloud, the artifact broker asks the vendor for the video's existing captions, and the cell files the timed transcript as the Source's original.
- The broker serves the route only for cells on its own enabled list, under a fleet-wide daily credit cap. That list is the one switch; a cell not on it saves the link only and causes no vendor call.
- A new outcome `saved_text_only` joins the closed outcome set: the Source holds the work's text but not its media file.
- A host row may declare a canonical address and where each link form carries the item's id, so all share links to one video map to one address.
- The transcript document begins with a provenance header that the service writes: the captions' origin, the vendor, the date, the language and the duration.
- Captions only: the broker never asks the vendor to transcribe audio. A video without captions is saved as a link, with the upload step.
- The vendor's key lives only in the broker, behind a vendor-neutral adapter.

## Vendor

Three vendors were checked against their own documentation on 2026-12-07. Only Supadata documents a captions-only mode with segment timing. Its documentation does not price every failure answer, so a reliability check on Supadata measures that before release. The field was three vendors; a wider search is not part of this change.

## Capabilities

### Modified Capabilities

- `link-acquisition`: the route set, the outcome set, host-row canonical addresses, exceptions for the `captions-vendor` route to the fetch rules, and the Cloud captions route with its broker enablement, cap, failures and filing.

## Impact

- Code: `link_providers.py` (route, `canonical_url`, `id_from`, `id_shape`), the acquisition job, its duplicate lookup and its filing, `acquisition_broker.py` and `artifact_broker.py` (the captions operation, adapter, pool, enabled list and cap).
- Pack: `link-providers.yaml` (a YouTube row split from the stage-1 video-platforms row).
- Chart: the broker's vendor secret, the enabled-list ConfigMap mounted as a file, and values for the adapter, pool size and daily cap.
- Dependency: `acquire-sources-from-links` merges and archives first.
- Spend: one vendor plan sized to the daily cap.
- Tool text: one paragraph in the shipped ingest skill's tool reference.

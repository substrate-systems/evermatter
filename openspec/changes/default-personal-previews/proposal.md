## Why

People using Evermatter at home should get compact previews of new filings with the installed codecs and the default media settings.

## What Changes

- Select the existing image and video preview engine by default on personal installs.
- Let explicit media backfill request previews for earlier filings.
- Settle a preview whose record cannot be saved because its volume is full.

## Capabilities

### Modified Capabilities

- `media-previews`: Personal defaults, deliberate backfill and full-volume settlement.

## Impact

Media engine selection, backfill, and derived preview storage. The existing on-demand PDF preview and Cloud engine selection retain their current behaviour.

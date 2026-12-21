# original-fidelity Specification

## Purpose

Preserve original bytes and show agents exact image regions within their clients' limits. Keep saved derivatives traceable to their originals.

## Requirements

### Requirement: Views name their original

Every image view SHALL state the original's SHA-256, its source box in original pixels, rotation, scale, encoder and decoder, and whether it is lossy with the reason.

#### Scenario: An agent views a region

- **WHEN** an agent views a region of a stored image
- **THEN** the reply names the original's SHA-256, the box in original pixels, the scale, the encoder and the decoder

#### Scenario: A reduced bit depth

- **WHEN** a view's decode reduces a 16-bit original to 8 bits
- **THEN** the reply says it is lossy and names the reason

### Requirement: No view is upscaled

A view's scale SHALL NOT exceed 1 whatever size the caller requests.

#### Scenario: A request larger than the source box

- **WHEN** the requested size exceeds the source box
- **THEN** the view is the box at scale 1

### Requirement: Original-scale views are exact or refused

A view at `max_side: "original"` SHALL be an exact PNG within the client's inline bound, or SHALL be refused with the covering tile calls listed, and SHALL NOT be shrunk. When the covering tiles could, at worst, exceed one call, the refusal SHALL carry the original's link where one can be minted, as a tile reply does.

#### Scenario: An original view beyond the bound

- **WHEN** an original-scale view exceeds the tile bound
- **THEN** the server refuses it and lists the tile calls that cover it

#### Scenario: An original view beyond one call

- **WHEN** the tiles covering a refused original-scale view could exceed one call
- **THEN** the refusal names the original's link for the person, or the download call when no link can be minted

### Requirement: Tiles are lossless and bounded

A tile SHALL be a rectangle of the upright original's decoded pixels at scale 1 whose encoded size is within the per-image inline bound. A call SHALL decode the original once, stop at the per-call byte limit, and list the tiles it did not show.

#### Scenario: Reassembling a generated image

- **WHEN** every tile of a generated image is fetched
- **THEN** the reassembled pixels equal the image's upright decode

#### Scenario: A grid beyond the call's bytes

- **WHEN** the requested tiles exceed the per-call byte limit
- **THEN** the reply shows the earlier tiles, lists the others as not shown, and states each tile's measured bytes

### Requirement: Caller rotation

`rotate` SHALL turn the upright image by 90, 180 or 270 degrees clockwise.

#### Scenario: A quarter turn

- **WHEN** `rotate` is 90
- **THEN** the view is the upright image turned 90 degrees clockwise

### Requirement: Derivative keys fail closed

The grant checker SHALL refuse a claim that holds `tile` with `region`, an image key with `range`, an optional key on a native claim, an unknown key, or a key whose value fails its validation.

#### Scenario: A claim with conflicting keys

- **WHEN** a claim holds `tile` and `region`
- **THEN** the checker refuses it

#### Scenario: An image key beside a time range

- **WHEN** a claim holds `region` and `range`
- **THEN** the checker refuses it

#### Scenario: An unknown key

- **WHEN** a claim holds a key the checker does not list
- **THEN** the checker refuses it

#### Scenario: A rotation that is not a quarter turn

- **WHEN** a claim holds a `rotation` other than 90, 180 or 270
- **THEN** the checker refuses it

### Requirement: Whole-file routes refuse derivative claims

A whole-file response SHALL send no bytes for a claim that holds a derivative key.

#### Scenario: A region claim on the native route

- **WHEN** a `region` claim reaches the native route
- **THEN** no bytes are sent

#### Scenario: A tile claim on the native route

- **WHEN** a claim with a `tile` key reaches the native route
- **THEN** no bytes are sent

#### Scenario: A region claim on the HTTPS route

- **WHEN** a `region` claim reaches the HTTPS download route
- **THEN** none of the whole original's bytes are sent: the response is the region's PNG or a refusal

### Requirement: Derivative links are exact

A derivative link SHALL serve the requested box as PNG at scale 1 with a `Repr-Digest` header, and SHALL answer a busy download slot with `503` and `Retry-After`. A derivative fetch SHALL free its slot when its decode deadline expires, SHALL hold its slot until delivery ends under transport backpressure, SHALL check the caller's current download permission before it restores an evicted original, and SHALL serve every region that the minter linked.

#### Scenario: A person opens a derivative link

- **WHEN** a person opens a derivative link
- **THEN** the response is that box's PNG at scale 1 with `Repr-Digest`

#### Scenario: A view names its box's link

- **WHEN** an image view shows a region or a tile on a personal server that makes download links
- **THEN** the view names a derivative link to that box with its seconds left, and a view of the whole image names none

#### Scenario: A Cloud view of a region

- **WHEN** an image view on a Cloud cell shows a region or a tile
- **THEN** the view names the box's recipe and no derivative link

#### Scenario: Both download slots are busy

- **WHEN** a derivative link is opened while every download slot is busy
- **THEN** the response is `503` with `Retry-After` and no bytes

#### Scenario: A fetch past its decode deadline

- **WHEN** a derivative fetch is still decoding or encoding at its deadline
- **THEN** the fetch stops, frees its download slot and sends no partial image

#### Scenario: A slow reader

- **WHEN** the reader of a derivative link takes the PNG slower than the server writes it
- **THEN** the fetch holds its download slot until the last byte is delivered

#### Scenario: An evicted original behind a link

- **WHEN** a derivative link names an original whose local copy was evicted, and the caller can no longer download it
- **THEN** the response is a refusal and nothing is restored

#### Scenario: A wide region

- **WHEN** a view mints a link to a long, narrow region that fits the decode and PNG limits
- **THEN** opening the link returns that region's PNG

### Requirement: Originals carry their digest

A whole-original download SHALL send `Repr-Digest` of the stored bytes.

#### Scenario: A whole original

- **WHEN** a client downloads a whole original
- **THEN** `Repr-Digest` equals the original's recorded SHA-256

### Requirement: Client image limits are data

The client class's image limits SHALL come from a data file naming each row's documentation and read date, and an unknown client SHALL use the `default` row. The longest name prefix that a client's name starts with SHALL select its row.

#### Scenario: An unknown client

- **WHEN** a client matches no row
- **THEN** the `default` row sizes its images

#### Scenario: A client with its own row under a shorter prefix

- **WHEN** a client named `claude-code` connects
- **THEN** the `claude-code` row sizes its images, not the `claude` row

### Requirement: Measured client ceilings size the call and the inline image

Where a client's measured behaviour is stricter than its provider's documentation, its row SHALL keep `call_bytes` and `inline_bytes` under the measured ceilings with a stated margin, and SHALL name the client, transport and date of the measurement, and say that it holds for the client release of that date. Tile sizing SHALL keep each tile's worst-case PNG within `inline_bytes`, and a call's images and repeated readings SHALL stay within `call_bytes`.

#### Scenario: A client that drops a large reply and re-encodes a large image

- **WHEN** Claude Code reads every tile of a generated noise image larger than one call
- **THEN** every call's images stay within its row's `call_bytes`, and every tile arrives as a PNG within its row's `inline_bytes`

#### Scenario: Readings add text to every tile entry

- **WHEN** the page holds readings that overlap every tile of a call, and the call's images alone fill `call_bytes`
- **THEN** the call leaves tiles out and lists them with `next_call`, so that its images and the readings its entries repeat, which the reply sends twice, stay within `call_bytes`, which leaves room for the reply's fixed text

### Requirement: Replies say what reaches the model

Every image reply SHALL say that tiles are exact, lossless PNG. It SHALL say that the client passes its images to the model unchanged only when the client's row records a measurement that covers the limits in force; otherwise it SHALL say that a client may re-encode or shrink a large image.

#### Scenario: An unmeasured client

- **WHEN** a client whose row records no measurement reads a tile
- **THEN** the reply says that a client may re-encode or shrink a large image

#### Scenario: A setting above the measured limit

- **WHEN** a setting raises a measured client's inline limit above its row
- **THEN** the reply and `read_instructions` no longer claim that the client passes images unchanged

### Requirement: Derivatives never replace originals

Saving a derivative SHALL create a new filing without changing the original's binding. The filing SHALL cite the original in `sources:` through the `derived_from` relation only after binding its path, hash and companion under the saving caller's full download authority. The citation SHALL be independent of the private render verdict.

#### Scenario: A derivative is saved

- **WHEN** a derivative is saved with its original as its source
- **THEN** it is a new filing and the original's hash and path are unchanged

### Requirement: Lineage verification does not reveal pixels

The server SHALL record a lossless derivative as `verified` only for a caller who may read the original under the same release decision, with the decoder identity; for any other caller it SHALL record `declared` without comparing.

#### Scenario: A caller who cannot read the original

- **WHEN** a caller who may not read an original saves a derivative claiming it
- **THEN** the lineage is `declared`, no edge is added and the reply does not say whether the pixels match

#### Scenario: An agent keeps the exact PNG of a region

- **WHEN** an agent sends the exact PNG with the view's `derivative` argument and the server verifies its render against the readable original
- **THEN** the new Source lists the original in `sources:` and the private receipt records `verified` with the decoder identity

#### Scenario: The attachment differs from the rendered PNG

- **WHEN** the attachment differs from the exact render, the proof is unavailable or verification runs out of time
- **THEN** the Source keeps the attached bytes unchanged and records `declared` without disclosing the reason

#### Scenario: An existing file has another recipe

- **WHEN** an agent files an existing PNG under a new recipe and retries that request
- **THEN** the first save creates a separate filing and the retry reuses that filing without changing its committed verdict

#### Scenario: The caller loses access to the parent

- **WHEN** the caller retries the save and reads the new page after losing access to its parent
- **THEN** the reply confirms the save and neither result exposes the withheld link, recipe, verdict or decoder

#### Scenario: The reader can see the parent page but cannot download its original

- **WHEN** the reader opens two filings citing the same bound parent, one verified and one declared
- **THEN** the parent citations are identical and neither page nor a replay discloses a render verdict

#### Scenario: The client changes processes

- **WHEN** a client sends the exact PNG to a process that has no proof of its render
- **THEN** the server keeps the uploaded bytes and records `declared` privately

### Requirement: Discovery tells the truth

When a verified client binding's last recorded tool list predates the served surface fingerprint, `read_instructions` SHALL name the binding and the refresh action, and SHALL say the list is older than the release, not that an operation is missing.

#### Scenario: A stale client list

- **WHEN** a client binding's last list is older than the served fingerprint
- **THEN** `read_instructions` names the binding and says to refresh the connector

#### Scenario: A client with no binding

- **WHEN** a connection has no verified client binding
- **THEN** `read_instructions` says its tool list is not tracked and names no refresh

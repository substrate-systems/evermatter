## Rulings (contestable)

1. **A tile is exact to the decoder's output, and says so only when true.** `lossy` is false only when the decode keeps the original's bit depth, mode and colour profile; a reduced bit depth or a raw rendering is labelled lossy with its reason. The exact original bytes stay available through the whole-file download, which is the operator's rule for bytes.
2. **A person-opened link is a sufficient delivery** where a client cannot fetch. No inline delivery beyond the existing native resource (an original up to its size bound) is added; it returns only if a probe shows a client that uses one.
3. **The split follows one dependency**: the grant checker must deploy before any minter emits a new key. Readings depend on neither.

## D1. Derivatives ride the existing download grant

Options: a new grant version, unsigned query parameters, or optional signed keys beside `artifact`. Taken: optional signed keys, as `serve-media-moments` adds `range`. A query string is unsigned, and a short id names a grant, not a URL; a new version duplicates the checker.

The checker in `upload_tokens.py` accepts its required keys plus any of `range`, `region`, `rotation`, `tile`, each validated, and refuses every other key. Absence of a key means the whole file. `region` passes `image_view.resolve_region`. `rotation` is 90, 180 or 270 clockwise after EXIF upright. `tile` is exactly `{side, col, row}`. The checker refuses `tile` with `region`, an image key with `range`, and any optional key on a native claim, whose route serves whole files.

A derivative fetch runs the existing whole-file checks, then decodes, cuts, turns and encodes PNG. It takes a download slot like a whole-file fetch but answers a busy slot with `503` and `Retry-After`, as the `range` design does, never `404`. Links are minted only for a region or a tile; a whole original keeps its existing link. Closest existing option: whole-file `/download`. Gap: a pixel-derivative response.

## D2. Lossless bounded tiles, within the conversation's budget

A tile is a rectangle of the upright original's decoded pixels at scale 1, PNG in the decoded mode. The grid is `ceil(W/side)` by `ceil(H/side)`; edge tiles are smaller, never padded. The side is the smaller of the client class's no-resample side and the largest side whose worst-case PNG fits the per-image inline limit, so a tile never shrinks.

Two costs shape the call, because the request limit is shared by the whole conversation and every decode holds the process-wide decode lock:
- `tile` takes a list of `[col, row]`. One call decodes the original once, encodes the tiles in order, stops at the per-call byte limit, and lists the tiles not shown, as a multi-image view already does.
- Each reply states the measured PNG bytes of the tiles it encoded. For the tiles it did not encode it states a worst-case bound computed from their pixel count, labelled as a bound, so no call encodes the whole grid. When the bounds of the whole grid exceed the per-call byte limit, the reply says that the whole original takes several calls and names the whole-original link, which is the delivery for a whole original.

`max_side: "original"` follows the same rule: an exact PNG within the bound, or a refusal listing the covering tile calls, never a shrunk view. Downscaled views stay JPEG and say so.

The client class is a hint, not an identity: the MCP `clientInfo` sizes images and grants nothing, and a stateless remote request often carries none, so the User-Agent is the fallback, and an unknown client gets `default`. Rows live in a data file with the documentation URL and read date; existing deployment settings override per machine.

## D3. Truthful per-connection discovery

The `media.image` operation is listed from served variants. Cloud withholds it until the cell runs its engine; `EVERMATTER_DISABLE_TIER2` removes `read_media`. No code path found lists it wrongly, so the observed omission is unverified; a tool list cached by a client before a release is the likely cause.

Taken: the discovery transform records each `tools/list` against the verified OAuth client binding of the connection, with the surface fingerprint; a client without a binding is not tracked and `read_instructions` says so. `read_instructions` and `memory_settings` name a binding whose last list is older than the served fingerprint, with the action: refresh that connector. The fingerprint covers a whole release, so the message says "older than this release", never "missing an operation". `read_instructions("media.image")` returns this connection's features: served or withheld with its reason, view features, the client class with limits and source, and the deliveries. Calls keep resolving against served operations. Rejected: per-session enums, because limits are not operations.

Vocabulary: operation names are closed API sets in code; media kinds, rotations and `reader.kind` are closed protocol values; client classes are data; `reader.engine` is text that no code branches on. No vault vocabulary is added.

## D4. Lineage; originals stay originals

Every view and derivative response names `original_sha256`, its source box in original pixels, rotation, scale, the encoder, and the decoder with its version, and sends `Repr-Digest` (RFC 9530); whole-original downloads send it too. Lineage uses the registered `derived_from` relation: a saved derivative lists its original in `sources:`, so the double-counting audit and every census already see it. A derivative saves as its own filing; pool objects are immutable, Sources and Evidence are append-only, and preservation never overwrites.

The server may verify a lossless recipe by recomputing it and comparing pixels, recording `verified` with the decoder identity. It does so only for a caller who may read the original under the same release decision; for anyone else the lineage is recorded as `declared` without telling whether it matches, so a guess cannot be tested against the original. `verified` holds for the decoder build that recorded it.

## D5. Programmatic originals

No new inline delivery. `download_files` keeps its existing deliveries: an HTTPS link, and the native resource for an original up to its size bound. A client that can use neither takes the person-opened link. Unverified: which clients consume either; live validation decides whether a later change is worth making.

## D6. Readings

A reading unit holds `original {sha256, size}`; `region` as upright fractions `[x, y, w, h]` with an optional `page`, or `[start_sec, end_sec]`; `text`; `confidence` in [0, 1] or null (never 0 for unmeasured); bounded `alternatives`; `reader {engine, kind: server|client|person}`; `id`, `revises`, `retracted`. Units only append.

Relation to existing text: timed transcripts keep linking text to time; readings extend that to image regions and add revisions and uncertainty. Server OCR today feeds the searched extracted text. The extracted text an original has today stays its base searched text, whichever OCR reader produced it and with the confidence floor it already applies; this change does not alter which reader's text is chosen. Readings are an overlay on it:
- Search indexes each chain's latest unretracted client or person reading whatever its confidence, because a person's reading is not a guess to be filtered.
- Where the base text has word boxes (server readings), a client or person reading removes from search the base words whose boxes lie inside its region, and no others.
- Where the base text has no boxes (a second reader's text), the overlay is additive: the client reading is searched too, and the reply to the attach says the base text could not be narrowed, so a wrong word stays findable.
- Alternatives and superseded text stay unsearched.
Task 3.4 owns the overlay. No code names a model; `reader` is data.

Options: a page block, a Records collection, a companion file, private state. Taken: a fixed heading and fenced JSON block in the original's own page, with a frontmatter count, as passage evidence does. A Records collection would flood the person's collections; a companion file needs every census, move and export owner to learn it; private state is not exported. Known cost: a page change alters the page revision that a download admission checks, so an attach during a download refuses that download with the existing retry-able refusal; task 3.2 tests that the retry succeeds. Writers: an attach operation under `change_media`, hash-bound like speech attach, and server OCR, which keeps its word boxes. Views return overlapping readings.

## D7. Rollout and rollback

1. PR 1: the checker (one validator table shared with `range`, whichever lands first), routes refusing the keys, inline view fidelity, discovery, `Repr-Digest` and lineage. None mints a new key.
2. PR 2: the minter and derivative route, after PR 1 has been released. Version skew costs a refused link, never leaked bytes, because the older checker refuses an unknown key; the minter therefore needs no proof that every deployment has upgraded.
3. PR 3: readings, independent of both.

Rollback: PR 2 reverts cleanly; live derivative links (short TTL) fail closed. Readings enrol a compatibility identifier beside the existing ones, so no managed downgrade runs a release whose reconcile drops the block.

## Not verified

The observed missing `media.image` connection, any client's use of the native resource or link, provider image-size limits, and the real PNG size of a photographic tile. The last is a task: the proof uses a generated image of incompressible noise, the worst case, as well as a flat one.

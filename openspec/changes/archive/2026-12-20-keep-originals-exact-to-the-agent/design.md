## Rulings (contestable)

1. **A tile is exact to the decoder's output, and says so only when true.** `lossy` is false only when the decode keeps the original's bit depth, mode and colour profile; a reduced bit depth or a raw rendering is labelled lossy with its reason. The exact original bytes stay available through the whole-file download, which is the operator's rule for bytes.
2. **A person-opened link is a sufficient delivery** where a client cannot fetch. No inline delivery beyond the existing native resource (an original up to its size bound) is added; it returns only if a probe shows a client that uses one.
3. **The split follows one dependency**: the grant checker must deploy before any minter emits a new key. Readings depend on neither.

## D1. Derivatives ride the existing download grant

Options: a new grant version, unsigned query parameters, or optional signed keys beside `artifact`. Taken: optional signed keys, as `serve-media-moments` adds `range`. A query string is unsigned, and a short id names a grant, not a URL; a new version duplicates the checker.

The checker in `upload_tokens.py` accepts its required keys plus any of `range`, `region`, `rotation`, `tile`, each validated, and refuses every other key. Absence of a key means the whole file. `region` passes `image_view.resolve_region`. `rotation` is 90, 180 or 270 clockwise after EXIF upright. `tile` is exactly `{side, col, row}`. The checker refuses `tile` with `region`, an image key with `range`, and any optional key on a native claim, whose route serves whole files.

A derivative fetch runs the existing whole-file checks, then decodes, cuts, turns and encodes PNG. It takes a download slot like a whole-file fetch but answers a busy slot with `503` and `Retry-After`, as the `range` design does, never `404`. Links are minted only for a region or a tile; a whole original keeps its existing link. Closest existing option: whole-file `/download`. Gap: a pixel-derivative response.

Four delivery rules bound a derivative fetch, and each one closes a defect that review found:

1. One deadline covers decode and encode. When it expires, the fetch stops and frees its slot.
2. The fetch holds its slot until the last byte is delivered. It sends bounded chunks and waits on transport backpressure, so a slow reader cannot queue a whole PNG and free the slot early.
3. Before a fetch restores an evicted original, it checks the caller's current download permission. The restore and its low-space refusal are scoped to that caller and run off the event loop.
4. Minting and serving use one bound. A region link is a rectangle that fits the decode-memory and PNG-size limits. The square tile grid of D2 bounds inline tiles only, so it never refuses a region that was minted.

A derivative link lives at most `upload_tokens.DEFAULT_TTL`, and it fails closed after that; the in-process short-link table can drop it sooner. A view states each link's seconds left, as a download delivery does. Cloud mints no derivative link. A save of the exact inline PNG still verifies in the process that rendered it, as D4 says; any other save there is recorded as `declared`.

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

Every view and derivative response identifies the original hash, source box, rotation, scale and codecs. Downloads send `Repr-Digest` (RFC 9530). A derivative has its own filing. Neither the original binding nor the bytes of either object change.

For a region or tile, `read_media` returns the complete `derivative` argument beside the image. The agent passes it unchanged as `options.derivative` with one file to `save_source`. It contains the binary path `path`, `original_sha256` and the D1 region or tile, including any rotation. The server validates this shape before admission. It accepts no verdict, decoder, link or extra field. A correction, import, text or batch save cannot make this claim.

The Source writer keeps the attachment as supplied and commits its page and private Source receipt together. Bypass file-only duplicate reuse. Scope the receipt to the caller, save fields, normalized claim and file identity. A different recipe for the same bytes creates another filing. An exact retry keeps the original verdict even after proof expires.

Keep the claim, verdict and any decoder in the private receipt only. New and replayed replies confirm the save under the existing disclosure rules. Neither exposes those private fields.

Separate parent identity from render verification. The existing `sources:` link records the caller's citation of a bound parent. At save time it requires the original's current full download authority, the exact path and hash and a readable companion. The writer emits the same citation for either verdict. An unbound or unauthorized claim never creates an edge. The double-counting audit and sensitivity inheritance follow the registered `derived_from` edge.

At read time, existing provenance rules may show that citation to someone who can read the parent page without downloading its file. The link cannot signal a match. Check that the caller sees identical parent provenance for a matching PNG and a different encoding under partial access. Withhold the citation when the parent page falls below the release floor.

Use the render already made by an exact view or a D1 download. Keep a bounded, process-local record of each lossless, scale-one PNG's digest and decoder. Key it by deployment, original path and hash, and normalized recipe. Store no pixels. Verification requires a matching render in the process handling the save. After eviction, restart or a handoff to another process without that render, keep the file as `declared`. This small cache avoids rerendering during a save, including in the Cloud codec sandbox.

Before comparing digests, bind the original and its companion through the existing read and release checks under the saving caller. At commit, recheck the same binding and authority. Require a companion link that round-trips through the vault's link format. Only an exact match of the rendered and uploaded bytes earns `verified` and the recorded decoder.

Without that match, record the caller's claim and `declared`. Never write a decoder or a reason. Never compare or infer parent facts for an unauthorized caller, including a queued write without the original caller's read authority.

Verification has one short allowance within the save budget. Use the bounded read worker in `request_budget.py`, take no waiting slot and never restore an evicted original. Skip verification on expiry or contention. A late worker cannot publish its result. Cost per save is independent of vault size. Ordinary saves do no extra work.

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

1. PR 1 adds the checker, routes that refuse the keys, inline views, discovery and `Repr-Digest`. None mints a new key.
2. PR 2 adds the minter, derivative route and D4 lineage after the checker and client sizing fixes ship. An older checker refuses a link with an unknown key.
3. PR 3: readings, independent of both.

Reverting PR 2 stops new links and claims. Outstanding derivative links fail closed. Keep the receipt reader for existing claims. Source pages keep their links.

A release before PR 2 does not know the `derivative` option. An exact retry of such a save then fails with `INVALID_ARGUMENT`, because the older `save_source` has no `options.derivative` field. The saved Source and its page stay as they are.

The first OCR write with word boxes or the first attached reading registers `media-readings-v1`. Older releases refuse that store. The supported rollback keeps the identifier and readings-aware search, plain reads and reprocessing. Never restore an export into an older release. It would expose withdrawn readings as searchable text.

## D8. Merging main into this change

The derivative route is a sibling of the whole-file and excerpt download routes, and its skill text sits in the shared, stamped scaffold skills. A merge of `main` can change either without a conflict that shows it.

1. Merge `main` once, just before enabling auto-merge. Do not merge it while a review is open.
2. Follow "Merging main into a task branch" in `docs/agent-guidance/worktrees.md`, every step, including the remerge-diff of step 6.
3. Confirm that the remerge-diff removes no line of this change's `box_link` and `options.derivative` sentence in `workflow-skills/evermatter-media/SKILL.md`, and that `git grep box_link` still finds it there.
4. List `main`'s changes to `server_transfer.py`, `artifact_recovery.py`, `image_view.py`, `commands.py`, `upload_tokens.py` and `download_links.py`.
5. For each new refusal, header or admission check on the whole-file or excerpt route, apply the same rule to `_send_derivative` and `box_links`, with a test.
6. Run `tests/test_tool_schema_budget.py`. If a tool is over its ceiling, shorten this change's text before raising a budget.
7. Ask for review only after the hosted "package build" and "capabilities doc" jobs pass on the merged head.

## Not verified

The observed missing `media.image` connection, any client's use of the native resource or link, provider image-size limits, and the real PNG size of a photographic tile. The last is a task: the proof uses a generated image of incompressible noise, the worst case, as well as a flat one.

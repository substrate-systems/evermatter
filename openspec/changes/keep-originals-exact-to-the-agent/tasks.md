## 0. Before PR 1

- [x] 0.1 Edit the image requirement in the active change `show-preserved-images-to-agents` so that shrink-to-fit applies except at `max_side: "original"`, which this change's "Original-scale views are exact or refused" governs. That change stays unarchived until its own open task is done; no archive is a prerequisite here.

## PR 1: checker, view fidelity and discovery

Split reason: the checker must deploy before any minter emits a key; nothing here mints one.

- [x] 1.1 Accept and validate `region`, `rotation` and `tile` in the grant checker; refuse them at whole-file and native routes; tell the owner of `range`.
- [x] 1.2 Add `rotate`, a multi-tile `tile` call, exact PNG, a byte report per tile and the `lossy` reason to `media.image`, on a personal install and the Cloud child.
- [x] 1.3 Add the client image limits data file; the class choice uses the User-Agent and `clientInfo` as hints only.
- [x] 1.4 Record each `tools/list` against the verified client binding; add features and the stale-list message to `read_instructions`.
- [x] 1.5 Send `Repr-Digest` on whole-original downloads. The same helper serves derivatives in task 2.1; lineage moved to task 2.3.
- [x] 1.6 Update the scaffold media skill, fixtures and the user note.
- [ ] 1.7 Real-model check on generated images: an agent reads small text by tiles, stops when the conversation budget is reported, and relays a stale-connector outcome.

Proof: a generated large image of incompressible noise and a flat one, tiled through the MCP client on both paths, reassemble pixel-equal to their upright decode, and the noise grid's worst-case bound exceeds the per-call limit so the reply names the whole-original link.

## PR 2: derivative links

Split reason: it is the only task that mints a new key, so PR 1 must be released first.

- [ ] 2.1 Mint derivative links for a region or a tile; serve them on `/download` with `503` and `Retry-After` for a busy slot.
- [ ] 2.2 Real-client check of one derivative link on a generated image, by the operator's manager after release.
- [ ] 2.3 Record lineage through `derived_from` and `sources:` with `verified` or `declared` and the decoder identity. No save operation takes a derivative yet, so this task first names the operation and its argument in the design, then builds it.

Proof: a derivative link returns a PNG pixel-equal to its box, and an older checker refuses the same link without sending bytes.

## PR 3: readings

Split reason: a stored page format with its own rollback and review; it needs nothing from PR 1 or 2.

- [x] 3.1 Add the block format, its count and the compatibility identifier.
- [x] 3.2 Add the attach operation, revisions and retraction; test that a download that raced an attach succeeds on retry.
- [x] 3.3 Turn OCR word boxes into server readings.
- [x] 3.4 Search the overlay of D6: indexed client and person readings, base words inside a reading's region removed only where the base text has boxes, the attach reply stating when it could not narrow; return overlapping readings with views.

Proof: a server OCR reading and a client reading with alternatives, then a revision and a retraction, round-trip through `read_page` and search in file and store mode, survive reprocess and export, and search returns only the current text.

Each PR runs the strict OpenSpec gate.

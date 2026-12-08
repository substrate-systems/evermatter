# Tasks

## 0. Dependency and vendor

- [ ] 0.1 Rebase on main after `acquire-sources-from-links` merges and archives.
- [x] 0.2 Run the reliability check on Supadata, and on SearchApi as the plan's comparison arm: success rate with its interval, latency, and the credits charged for each answer, including private, restricted and rate-limited answers, which its docs leave unpriced. Set the cap's per-request cost from it. Record the run in the eval-runs collection.

## 1. Pack and cell

- [x] 1.1 Add `captions-vendor` to the route set; let host rows carry `canonical_url`, `id_from` and `id_shape`; add the canonical-address function to `link_providers.py`.
- [x] 1.2 Split `youtube.com` and `youtu.be` from the `video-platforms` row into a `captions-vendor` row with the attributes in design D1.
- [x] 1.3 Look up duplicates by the canonical address and the URL as given.
- [x] 1.4 Add `saved_text_only`; file the `.txt` original with its service-written provenance header and the form `full-text`; build each next step from the cell's enabled engines.

## 2. Broker

- [x] 2.1 Add the captions operation under the `acquire` grant: host-row check, enabled-list file re-read on change (shipped empty), canonical address, no origin or site-policy fetch.
- [x] 2.2 Add the vendor-neutral adapter set, the Supadata and SearchApi adapters with `mode=native` on every call, its pool, timeouts, the bounded retry, the job poll and the outcome mapping.
- [x] 2.3 Add the daily cap counted at the worst-case cost, the quota-spent alert, and key redaction in replies, logs and metrics.
- [x] 2.4 Chart: the vendor secret, the enabled-list ConfigMap mounted as a file, and values for the adapter, pool size, cap and per-request cost.

## 3. Guidance and proof

- [x] 3.1 Add one paragraph to the shipped ingest skill's tool reference: what a YouTube save keeps and how to add the file.
- [x] 3.2 MCP-level tests through the gateway, broker and cell fixtures with a loopback fake vendor, covering every scenario in the spec delta, including no vendor request for a cell not on the list and `mode=native` on every request.
- [ ] 3.3 Installed check on the canary cell through a hosted chat app: a captioned video, the same video by another share link, a video without captions, and a long lecture. Evidence: a private run record, noted in the PR.

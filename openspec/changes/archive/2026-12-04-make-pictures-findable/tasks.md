## 1. Metadata terms

- [x] 1.1 Add `ParsedPage.metadata_terms` for image pages from `page_mappings`, collection paths, `artifact_location` scope folders, the stated `capture_date`/`capture_time` (no `captured` fallback) and the camera
- [x] 1.2 Read the terms at every lexical token site (page rows, `stem_set`, scan-mode BM25) and the chunk builder; move `lexstore.SCHEMA_VERSION`; add `PICTURE_TERMS_VERSION` with a re-chunk trigger in file mode, store mode and the CLI
- [x] 1.3 Measure the rebuild on a generated 20,000-page vault; keep the figures in private evidence
- [x] 1.4 Test the album and month match, the second import path, the date correction and the unchanged page bytes

## 2. Labels and pointers

- [x] 2.1 Add `label` to picture hits from the same frontmatter
- [x] 2.2 Add picture pointers to note hits from the body as the link listing reads it, resolved with `normalize_wikilink` under the reader's view, input capped at twenty, three per result page in rank order with a marker on a cut note, each pointer release-checked when built, on released hits after the shared cache and before the move
- [x] 2.3 Let the `media_view` move count pointers as viewable pictures
- [x] 2.4 Measure the hydration cost before and after on a workload whose note hits link pictures; the change must add only a bounded difference
- [x] 2.5 Test the label pair, the embedded photos, the withheld photo, the reader-scoped name and the move

## 3. Verification and delivery

- [x] 3.1 Replay the private held-out picture and note search cases on a vault copy with a fresh index, before and after, case by case with an interval; a loss on note cases blocks the merge unless the owner accepts it. The note gate did not pass; the owner accepted the trade-off named in the design's risks on 2026-11-30.
- [x] 3.2 Run a real-model check: an agent asked to compare photos from two named phases of an album finds, orders and views them (3 draws, base commit as control)
- [x] 3.3 Add a user note
- [x] 3.4 After release and install, the owner runs the acceptance question on the reference install. The owner ran it on the desktop install on 2026-12-04, and it passed.

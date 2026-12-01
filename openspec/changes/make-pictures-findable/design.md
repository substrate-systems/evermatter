## Context

**Stored pictures.**
- A stored picture is a binary plus a Markdown page named `<binary name>.md` beside it. Uploads (`preserve`) and imports (`adoption_plan.Destinations.allocate`, `artifact_of`) follow the same rule.
- An import records `import_collection` and `collection_path` (the original's path inside the collection, file name included). When the same bytes arrive from more paths, it adds `also_imported_from`, and `adoption_plan.page_mappings` lists every recorded path.
- Capture fields reach frontmatter at the extraction commit and through `capture_backfill`. The capture-date filter reads them through `structured_filters.page_view`, which falls back to the `captured` day when the file states no date.

**What search reads today.**
- The full-text rows and the embedding chunks read `title + search_body`.
- `search_body` is a withholding cut that other code relies on: claims, the working set, and the excerpt path.
- Semantic units parse the raw body.

**What already exists for links.**
- `vault.normalize_wikilink` resolves a picture link to its page.
- `find._outbound_wikilink_paths(page, visible=…)` resolves a page's stored body links (`RankingPage.outbound_targets`) for one reader.
- `read_page(links=true)` lists inbound and outbound links.
- `relation_of` and the graph lane surface relation-bound frontmatter links.
- Content that a hit takes from another page is lent and released per page and per principal (`Hit.lend`, `drop_borrowed`, egress). Per-principal data stays off candidates in the shared find cache.

**Latency bars:** `governed-hybrid` 200 ms p95 and `governed-stage-hydration` 8 ms p95 (`src/exomem/request_latency_contract.json`). The hydration bar is diagnostic and gates nothing. This change does not judge itself against the bar; it bounds and measures only its own added cost. The planned scale is 20,000 pages and 100,000 visual rows (`add-face-search`).

**Sources consulted, by problem:**
- Stale or missing context: Anthropic, "Effective context engineering for AI agents" (2025).
- Agent-facing result shape: Anthropic, "Writing effective tools for agents" (2025).
- Deciding whether the change helps: Anthropic, "Demystifying evals for AI agents" (2026).

## Goals / Non-Goals

**Goals:**
- A picture is findable by the words of its album, folder and date.
- A picture hit reads as what it is.
- A note hit shows its pictures.

**Non-goals:**
- Generated descriptions.
- Removing the tag and caption paths.
- Recall changes.
- Cloud browser links.
- Rewriting stored titles.

## Decisions

**D1. A separate derived field, `metadata_terms`, read by every lexical token site.**
- `ParsedPage.metadata_terms` is empty except for pages whose `media_type` is `image`. For a picture it holds one line:
  - every album name from `adoption_plan.page_mappings`;
  - the folder segments of each recorded `collection_path`, without its last segment;
  - for an upload, its scope folders from `preserve.artifact_location`;
  - its stated capture day, written as `2024-07-14`, `14 July 2024` and `July 2024`;
  - the camera make and model.
- **Date choice.** The day comes from `capture_date`/`capture_time` only. The capture-date filter's fallback to the `captured` day is left out on purpose: that is the day the file was stored, not the day the photo was taken, so writing it as words would make a photo match the wrong month.
- **Month names.** They are English; a vault in another language still matches the ISO form.
- **Token sites.** Every lexical token site reads the terms, and nothing else changes:
  - the full-text row (`lexstore` page rows, `stemmed`);
  - `ParsedPage.stem_set`, which feeds the corroboration gate (`_supported_stems`) and lexical visibility;
  - the scan-mode BM25 corpus (`bm25._doc_tokens`);
  - the embedding chunk builder.
  `search_body`, claims, excerpts, the literal check (`find_results.literal_tokens_present`, shared with excerpt anchoring and graph seeds), the substring lanes and semantic units stay as they are; a metadata line is not a claim, a passage or an excerpt anchor.
- **Upgrade triggers.**
  - **Full text:** `lexstore.SCHEMA_VERSION` moves by one. While the rebuild runs, lexical readers answer nothing. The build measures that window on a generated 20,000-page vault, keeps the figures in private evidence, and the PR states the outcome.
  - **Chunks:** a constant `PICTURE_TERMS_VERSION` and a trigger in each mode that re-chunks only image pages when it moves:
    - file-mode service: at worker start, enqueue `deferred_index` debt for image pages whose recorded version differs, so `semantic_drain` re-chunks them. The upsert the drain runs (`upsert_after_write_status`) records the page's picture-terms version in the same transaction as its rows, in a record that a full chunk replacement does not delete (unlike the transcript-layout receipt's triggers), so the trigger settles after one pass;
    - store mode: record `PICTURE_TERMS_VERSION` beside the vector sidecar's cursor; a mismatch makes the planner run one census (`_followed_seq` returns None), and the image page's vector stamp includes the version, so the census re-embeds only image pages and the reader withholds their stale rows;
    - CLI `index`: a per-path receipt, as `embedding_index._TRANSCRIPT_LAYOUT_VERSION` does.
  - The semantic-unit parser version does not move.

**D2. A display label on picture hits.**
- A picture hit gains `label`: `<album> · <folder> · 14 Jul 2024 18:02`, with the capture time as recorded and no time-zone conversion.
  - With no album, it uses its tree's label.
  - Missing parts drop out.
  - The time keeps photos from one day apart.
  - "Folder" is the last folder segment of the first recorded path.
- **Source.** The label reads the parsed page. `RankingPage.frontmatter` strips the import and capture fields.
- **Scope.** The label is not searched, not used for links, and not shown by `read_page`. The hit's `title` and `path` stay as they are.
- **Alternative rejected:** deriving the result title. The title feeds wikilink keys, the title lanes and about six hit builders. A hundred photos would share one title, and agents would write links that never resolve.

**D3. Picture pointers on note hits, decided per pointer.**
- For each note hit that the release step keeps whole (full release, nothing stripped), after the copy from the shared cache and before `read_next_action` attaches its move. A note released as an excerpt gets no pointers, as `read_page(links=true)` gives that reader no links:
  1. Take the note's outbound targets from its body as `link_summary` reads it for this caller (`egress.prose_for_caller`, which removes origin carriers). Take at most 20.
  2. Resolve each with `vault.normalize_wikilink(…, visible=reader)` in one loop. `_outbound_wikilink_paths` reads a page's own targets, not a released list.
  3. Keep the targets that are pictures, with one batched `pages.file_type` lookup per result page.
  4. Spend one budget of 3 pictures across the result page, in rank order. For each picture, parse the page and run the release check for this reader; a refused picture spends its slot too. Keep a pointer (`path`, `label`, `media_type`, `media_file`) only when that check passes. A note hit whose linked pictures the budget cut carries `pictures_truncated`, so the agent can open it with `read_page(links=true)`.
- Pointers are not lent fields. Each pointer is admitted or dropped on its own when it is built, so a withheld picture never clears the note's excerpt.
- Ambiguity follows the existing resolver under the reader's view: a bare name resolves only when it is unique among the pages that reader may see.
- **Out of scope for pointers:**
  - Frontmatter-bound links (`evidence`, `related`, `sources` and the other registry bindings) stay with `relation_of` and the graph lane.
  - Markdown image links (`![](x.jpg)`) are not stored targets.
- `read_next_action`'s `media_view` move counts pointers as viewable pictures. It keeps its single complete call for the first one and its "use media_file" rule for the rest. A surface that does not serve the picture kind gets no move.
- A picture's notes stay where they already are: `read_page(links=true)`.

## Risks / Trade-offs

- **Album-name queries.** Photos may crowd them. Verification replays note cases as well as picture cases. A short query that matches a folder or album name can rank that folder's photos above a note; the owner accepted this trade-off on 2026-11-30. A cap on photos that match only by their terms is the remedy if it bites in use.
- **Hydration cost.** Under a policy, each pointer costs a full release decision, which reads the picture page; the decisions are not announced for the store's batched decision, so a store-mode vault may pay one request each. Mitigation: pointers are built only for released hits, input is capped at 20 targets per note hit, and output at 3 per result page. A paired before-and-after probe, on a generated vault whose note hits link pictures, measures the added cost as a small bounded difference. The cap also holds without a policy, because every pointer costs the agent context.
- **Hosted search.** The projected path gets no pointers. It is out of scope.
- **English month words.** A non-English vault matches only the ISO date form. Mitigation: named here as a known limit.

## Migration Plan

Upgrade rebuilds the full-text rows (lexical reads answer nothing until it finishes) and re-chunks image pages once through each mode's trigger. Rollback: revert the release.

## Open Questions

None. The describer, the tag and caption removal, and recall are deferred, each with its own owner.

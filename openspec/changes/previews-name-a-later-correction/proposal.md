# Previews name a later correction

## Why

A reply shows a page in a few words: its authored summary, or its first paragraph. A correction is added further down the page, and the corrected text stays. So every preview is the same before and after the correction, and a first recall can state a value that the page itself has corrected. Only a full read shows it. A longer preview or a larger reply does not help, and an authored summary that is older than the correction has the same fault.

## What Changes

- A preview that states a claim that its page corrected keeps its own words and adds a notice: "Later correction:" and the text that holds now. The claim has to start inside the words that the preview shows, early enough to leave room for the correction. A claim without that room is left out of the words: a preview of the whole page only counts it, and a connection's reason says nothing of it.
- Any other preview of such a page only says how many of its lines were corrected, without a value. This includes a preview that states the corrected claim in other words: it keeps the old value, and the count is its only sign. It also includes a claim that starts behind the preview's cut. The reason of a connection quotes one line, so it answers for that line alone.
- This applies to the descriptions in the map and the turn slice, the reasons of connections, the identity line, the summary in the recent context, the ledes of a context pack and of a timeline, and the note lines of a topic brief.
- What counts as a correction is the recorded replacement: a unit that names another unit of the same page and replaces it, written on the page or held by the store as a relation.
- A catalogue from before this change is folded once in the background. Its rows keep serving, marked stale.

## Not in this change

- **A correction that the page does not record as one.** A later paragraph or observation that names nothing it replaces is an addition, and no preview calls it a correction. See the open decision in the design.
- **A corrected claim in other words.** Nothing compares meanings. A summary that repeats the old value in its own words keeps it, beside the count, until somebody writes the summary again. The reason of a connection then has no sign at all.
- **The excerpt of a search hit.** It quotes the passage that matched, which can be the old one.
- **A replaced page.** That is a relation between pages, which the lifecycle state already shows.

## Impact

- `page_preview.py` (new), `context_catalogue.py`, `working_set.py`, `context_pack.py`, `evolution.py`, `topic_brief.py`, `relation_registry.py`, `unit_edges.py`, `vault_store/relationships.py`, `read_engine_recall_work.py`, and `recall/catalogue.rs`, `recall/work/corpus.rs` and `recall/work/links.rs` of the native engine.
- The catalogue sidecar gains two columns. No page and no stored record changes.
- A description with a notice is longer, within the same limit, so a full map or slice can hold fewer lines.

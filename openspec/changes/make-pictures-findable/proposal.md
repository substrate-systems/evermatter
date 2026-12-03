## Why

A person who asks an agent for "my photos from the start of the summer trip" often gets nothing back when the photos hold no text. A stored picture can already be filtered by capture date, and links between notes and pictures already resolve. Three gaps remain:

- **Album, folder and date words.** Free-text search never sees a picture's album or folder, and it never sees its date written as words. An imported photo's page holds its file stem as its title and the OCR text as its body. Its album, folder and capture date sit in frontmatter, which no text lane reads. A request phrased as words ("July 2024", "summer trip") therefore misses it unless the agent thinks to use the date filter.
- **Unreadable hits.** A picture hit is titled with a raw camera stem such as `20240714_180233`. It tells the agent and the person nothing about where the photo belongs or when it was taken.
- **Note hits without their pictures.** A search that finds a note does not show the photos the note embeds. The agent must open the note and follow each link to reach them.

## What Changes

- **Metadata words.** Text search and the embedding chunks of a picture gain one derived line:
  - its album names, from every recorded import path;
  - its folder names;
  - its stated capture day, written as an ISO date and as day, month name and year (a photo with no stated date gets no date words, because the day it was stored is not the day it was taken);
  - its camera.
  The terms come from the page's own frontmatter and path. The page is never rewritten, and a corrected date moves the words on the next index.
- **A readable label on picture hits.** A picture hit gains a display label built from album, folder, capture date and time. The label is shown only. It is not searched, it does not replace the title, and links and `read_page` keep the stored title.
- **Note hits carry their pictures.** A result page carries up to three pointers to the pictures its note hits link or embed, shared in rank order. A note whose pictures the budget cut says so. Each pointer has the picture's label and file, and the existing next-action move tells the agent how to show them. Pointers are resolved per reader, and each one passes the reader's release check on its own, so a withheld picture is left out without touching the rest of the hit.

Out of scope:
- **Local picture descriptions.** The admission rule for server-side models allows only pinned frozen captioners, off by default where they emit prose. A describer gets its own change after its retrieval gain is measured.
- **Removing the image-caption and CLIP tag paths.** Two active changes still reference them. Removal follows once those owners agree.
- **Pictures in `recall_context`**, and **a browser link for Cloud pictures.**

## Capabilities

### New Capabilities

- `picture-findability`: metadata words for pictures, display labels on picture hits, and picture pointers on note hits.

## Impact

- **Code:**
  - `picture_terms.py` (new): the derived terms and the label; `find_types.py`, `bm25.py`, `lexstore.py` and `embeddings.py` read them;
  - `embedding_index.py`, `semantic_drain.py` and `vault_store/vectors.py`: the re-chunk triggers;
  - `picture_pointers.py` (new), called from `op_find` in `commands.py`: the pointers;
  - `governance/egress.py`: the hit allow-list gains `label`, `pictures` and `pictures_truncated`, and `pointer_release` decides each pointer;
  - `read_next_action.py`: the move considers pointers.
- **Out of scope:** the hosted projected search path gets no pointers.
- **Index:** one rebuild of the full-text rows and the picture chunks on upgrade, through their derivation versions. No vault writes and no backfill.
- **Tool surface:** no new tool or parameter. Picture hits gain `label`, and note hits gain `pictures`.
- **Undo:** revert the release; the next index restores the old rows.

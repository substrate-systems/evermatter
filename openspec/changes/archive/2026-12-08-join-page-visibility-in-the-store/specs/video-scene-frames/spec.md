## MODIFIED Requirements

### Requirement: Find Groups Frames Under the Parent Video

`find` SHALL collapse scene-frame candidates into the parent video's hit before rank fusion so a
multi-scene video yields at most one hit, and SHALL enrich that hit with `scene_frame` (the
vault-relative path of the best-matching frame) and `scene_match_at` (the matched timestamp,
mm:ss). A CLIP-lane video hit SHALL resolve `scene_frame` to the nearest persisted frame by
filename timestamp when the frames directory exists. A scene frame whose parent video is gone
SHALL surface as an ordinary standalone image hit. For a filtering caller in store mode, a
withheld frame SHALL lend its parent video no match.

#### Scenario: One hit per video

- **WHEN** a query matches the OCR text of several frames of the same video
- **THEN** exactly one hit is returned — the parent video's sidecar — carrying the best-matching
  frame's `scene_frame` and `scene_match_at`, and no frame sidecar appears as its own hit

#### Scenario: Cross-lane fusion counts the video once

- **WHEN** the same video matches both via its own CLIP vectors and via a frame's OCR text
- **THEN** the collapsed candidate fuses as one video across lanes and the parent's best score
  per lane is kept

#### Scenario: Orphan frame degrades gracefully

- **WHEN** a scene frame's `parent_media` target no longer exists
- **THEN** the frame surfaces as a standalone image hit

#### Scenario: A withheld frame lends its video no match

- **WHEN** in store mode a filtering caller may see a video but not its scene frame, and a query
  matches only the frame's OCR text
- **THEN** the video does not rank for that caller, as on the vault without the withheld frame
- **AND** no hit carries the frame's path or text

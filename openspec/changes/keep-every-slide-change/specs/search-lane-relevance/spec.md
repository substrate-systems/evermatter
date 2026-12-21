## MODIFIED Requirements

### Requirement: A Search Restricted To Pictures Ranks By Picture Match

A search SHALL be restricted to pictures when the caller's own filters require `page.file_type` to be `image` or `video`, through `file_types` or a top-level `$eq` or `$in` filter. Such a search SHALL rank the CLIP lane without the chance band and with the weight `clip_media_restricted_weight`. While its CLIP lane runs, it SHALL NOT count the retired tagger's tag paragraph, which the index holds in its own field. OCR text SHALL keep its vote.

#### Scenario: A weak picture match is ranked among pictures

- **WHEN** a search is restricted to images and the query's best image similarity does not clear the chance maximum
- **THEN** the CLIP lane still ranks the images by similarity
- **AND** the trace reports the band as `off` and `media_restricted` as true

#### Scenario: A restriction that admits notes keeps the band

- **WHEN** the caller's filters admit images and notes
- **THEN** the CLIP lane applies the chance band as for an unfiltered search

#### Scenario: A filter that names no picture kind keeps the band

- **WHEN** the caller's filters name no file kind and every page they admit happens to be a picture
- **THEN** the CLIP lane applies the chance band as for an unfiltered search

#### Scenario: Retired tag text does not outvote the best picture

- **WHEN** a search is restricted to video, the CLIP lane ranks one video's frame first, and other videos match the query's words only through the tag paragraphs of their frame pages
- **THEN** the video with the best picture match ranks above those videos
- **AND** those videos still rank by their own CLIP rows and by any OCR text that matches

#### Scenario: OCR text on an older frame still votes in a picture search

- **WHEN** a search is restricted to video, and the query matches the OCR text of a frame page that the retired tagger also wrote to, on a video that was never re-detected
- **THEN** that OCR text votes for its video in BM25, the keyword lane and the vector lane

#### Scenario: A search without the restriction keeps every vote

- **WHEN** a search is not restricted to pictures, and the query matches the tag paragraph of a frame page
- **THEN** that frame page votes for its video, with the same BM25 score as before this change

### Requirement: The Retired Tag Paragraph Has Its Own Index Field

When the index builds a frame page's rows, it SHALL hold the retired tagger's tag paragraph in its own field: a second `fts` column, a `tri` column and a chunk kind. The paragraph is the last one of the extracted text on a page whose extraction names the tagger's `+tags` component, when it starts with the tagger's `Tags:` prefix. No search SHALL read front matter to apply the field. The rows SHALL rebuild through the normal index path.

#### Scenario: A tagged frame's rows split at index time

- **WHEN** the index builds the rows of a frame page whose extraction names `+tags` and whose last paragraph starts with `Tags:`
- **THEN** that paragraph's tokens go to the tag field, and the rest of the page's text stays in the ordinary field

#### Scenario: A newer frame has no tag field

- **WHEN** the index builds the rows of a frame page whose extraction does not name `+tags`
- **THEN** all of its text stays in the ordinary field, a last paragraph that starts with `Tags:` included

#### Scenario: An upgrade rebuilds the rows

- **WHEN** an install upgrades to the release with the tag field
- **THEN** the lexical catalogue rebuilds through its schema migration, and only the tagger's frame pages are re-chunked in the text-vector index

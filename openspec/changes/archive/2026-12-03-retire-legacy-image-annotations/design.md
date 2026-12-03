## Decisions

Use the existing image decoder and OCR path for image extraction. Remove the legacy caption and tag calls and the code that only serves them. Keep the visual search encoders and their dependencies. Keep the package's `vision` extra so existing install commands still work.

Keep the stored extraction and derived search text. The legacy extraction identifier does not identify a generated span. A caption model can produce the same identifier as the tagger, and a long extraction can put its final line on a continuation. A filter that reads the identifier and the last line can hide genuine OCR.

Use the same publication contract across the upgrade. A pending result computed by an old worker can still publish its text and extraction identifier. A result computed by an upgraded worker uses the existing OCR and confidence handling.

A future cleanup needs evidence that binds generated text to the exact extraction and all affected parts. It also needs a measured plan for replacing old lexical and text-vector rows in both index modes.

## Proof

Check fresh image OCR with both retired settings enabled. Check both visual encoders and confirm the source description stays outside the extracted text. Publish an old worker's pending result with its OCR facts. Check successful completion, the stored identifier, the searchable text, and the exclusion of low-confidence words from search.

Drop references to the retired hook and tag threshold from the active Cloud model text. Keep its independent future caption decision.

## Release

Ship through the normal release. Record the installed release version and check fresh OCR in a test vault with both retired settings enabled. Check visual similarity search in the same install. To roll back, install the previous release with its compatible runtime and restore the prior settings. Stored pages and indexes need no migration.

## Why

Transformers 5 removed the image-to-text task used by the legacy caption pipeline. The image tagger can make unrelated pictures rank for a query. [Transformers 5 migration guide](https://github.com/huggingface/transformers/blob/main/MIGRATION_GUIDE_V5.md#vision-pipelines-that-should-just-be-vlms)

## What changes

- Retire the legacy caption and zero-shot image tag producers.
- Keep prior extraction text available for reading and search.
- Keep picture OCR, imported descriptions, and visual similarity search available.

## Capabilities

### Modified Capabilities

- `automatic-media-processing`: new image extractions use OCR without the retired producers.
- `multimodal-job-runtime`: remove the option to run the legacy captioner.
- `image-tags`: retire zero-shot image tagging.

## Impact

- The retired caption and tag settings can be removed from deployment configuration.
- No search index migration is needed. The upgrade can publish a result computed by the old worker.
- The Cloud caption decision still follows its own proof and release requirements.

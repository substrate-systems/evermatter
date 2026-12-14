## Context

`ocr_models.read_image` runs Tesseract orientation and script detection (OSD), then reads the image with the installed models for the detected script (`passes_for`). The model inventory reads each model's script from its own character set, so no language or script list lives in code.

Three readers were compared on a public multilingual page set: today's routing, routing with the script packs installed, and one combined pass over English plus seven script models (Latin, Arabic, Cyrillic, Devanagari, HanS, Japanese, Thai). The outcome:

- Today's install cannot read non-Latin text: it has no model for those scripts.
- Routing with the packs installed reads a page well when detection names the right script, and loses most of a photographed page when it names the wrong one.
- The combined pass reads non-Latin text on photographed pages too. Every listed model reads each picture, so it takes more CPU than one routed pass.
- A heavier neural reader is planned as a later change, a second reader for the pictures this pass reads poorly. It is out of scope here.

## Goals / Non-Goals

**Goals:** make non-Latin picture text findable on a personal install that opts in, with no new dependency, and without changing Cloud or installs that do not opt in.

**Non-Goals:** a second OCR engine; column-order repair; vertical Japanese; the combined pass on scanned PDF pages; any change to Cloud OCR; rereading completed pictures automatically.

## Decisions

1. **A configured list replaces detection for pictures.** The combined pass is the reader that was measured. Routing reads well when detection is right, and a wrong route on a photo loses most of its words. Cheaper hybrids, such as a combined pass only when detection is inconclusive, were not measured, and this change does not claim the combined pass beats them. A later change can try one against the same held-out set.
2. **A separate setting, not a new meaning for `EXOMEM_OCR_DEFAULT_LANGS`.** That setting is already the fallback when detection names no script, and Cloud images rely on it. A second setting leaves both meanings intact and makes the opt-in explicit.
3. **Names match by full or base name.** Distribution packages install script models as `script/<Name>`, and tessdata downloads place them at the top level. One list then works on both.
4. **Vertical, missing and unlisted models.** The pass leaves out vertical models: automatic layout misreads vertical columns. It skips missing models, because Tesseract fails the whole read when a named model is absent. Unlisted installed models stop reading, so the list is exactly what reads. An install that reads vertical Japanese today loses that vertical pass for pictures. The doctor names the missing and the unlisted models.
5. **Every case the list cannot serve falls back to routing.** That covers no list, no readable listed model, an engine that cannot list its models, and Cloud. A misconfigured list then degrades to today's behaviour, never to failure, and Cloud stays untouched even when its environment carries the variable.
6. **PDF pages keep routing.** Their OCR text keeps no confidence floor. The combined pass was measured, and will be checked, with the floor that pictures use. Installing the packs still changes PDF OCR: routing now finds a model for a detected non-Latin script, so a misrouted page is read with the wrong script's model instead of the default packs. The held-out check measures that effect too (rule 6).

## Load target and budget

Target: a personal install with up to 100,000 pictures and scanned PDFs. OCR runs in the serialized background media worker, never in a request. Personal installs run that worker without memory brakes or a job timeout, and Tesseract uses several cores.

Budget, checked in task 2.2 on a copy of a real picture set:

- the median added worker wall time per picture stays under 12 seconds;
- search latency stays within the route's existing budget while the worker reads, on a before-and-after of at least 200 searches each on the same instrument.

The pull request merges only after tasks 2.1 and 2.2 pass. A failed check keeps it unmerged, and the owner then decides whether to accept the result.

## Held-out check (before release, one run, one read)

An evaluator lane fixes this protocol and records it before the run. Then the run happens once, and its result is read once.

1. **Instrument.** The product's `ocr_models.read_image` and `OcrReading.split` at the commit to be released, on an install with the listed packs.
2. **Set.**
   - At least 60 unspent public pages from the same benchmark: at least eight per non-Latin script in scope, digital and photographed, paired by source page.
   - At least eight English or Latin multi-column pages.
   - Latin pages in other languages, where the annotations hold them.
   - Screenshot pages from a public keyed source that the evaluator names.
3. **Non-Latin rule.** Per script, the combined pass beats today's reader on recall. The 95% interval over source-page clusters must exclude zero.
4. **Latin rule.** Over Latin source clusters, the mean paired difference (combined minus today) in recall and in precision is each at least −0.03. The interval is reported beside it.
5. **Textless photos.** Use 200 photos that people have labelled as holding no text in a public annotated set the evaluator names. The combined pass may keep more characters than today's reader on at most 10% of them, measured as the Clopper–Pearson 95% upper bound.
6. **PDF proxy.** The digital pages, read under script routing with the listed packs installed, meet the Latin rule against today's reader on Latin pages and do not lose recall on any non-Latin script, scored on the full text, since PDF pages keep no confidence floor.

If any rule fails, the pull request stays unmerged.

## Migration Plan

1. Release the code. Nothing changes until an owner sets the variable.
2. On an install, install the listed models, set `EXOMEM_OCR_ALWAYS_LANGS`, restart, and run `evermatter doctor`.
3. Completed pictures keep their text. To reread them:
   1. Select the pictures whose stored OCR confidence is under the word floor, that kept low-confidence text, or that stored no OCR words.
   2. Show the owner the count, samples and the estimated worker time.
   3. After the owner's yes, reprocess them in batches through the existing per-file reprocessing.

Rollback: unset the variable and restart. Pictures that were reread keep their new text until they are reprocessed again.

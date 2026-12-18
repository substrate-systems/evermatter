## Why

A personal install reads text in pictures with Tesseract. Script detection routes each picture to the models installed for the detected script. Two gaps leave non-Latin picture text unfindable:

- A typical install has only Latin-script packs, so a picture detected as Arabic, Cyrillic, Devanagari, Han or Thai finds no model to read it.
- Installing the script packs is not enough. On photographed pages, script detection often names the wrong script or none. The page is then read with the wrong model, and a Latin photo read with a Cyrillic model loses most of its words.

A comparison on a public multilingual page set tried three readers. One combined Tesseract pass over English plus seven script models read non-Latin text that today's reader misses. It loads every listed model for each picture, so it takes more CPU than one routed pass; the owner chose to ship it with that cost. A heavier second reader for the scripts this pass still reads poorly is planned as a later change.

## What Changes

- A new personal-install setting, `EXOMEM_OCR_ALWAYS_LANGS`, names a model list (`eng+Latin+Arabic+…`). When it is set, OCR reads each picture once with the listed models that are installed, together, without script detection.
  - A listed name matches an installed model by its full name or its base name, so `Latin` matches `script/Latin` from a distribution package.
  - Vertical-text models and listed models that are not installed are left out of the pass.
  - Installed models the list leaves out stop reading pictures.
  - Scanned PDF pages keep routing by script: their text keeps no confidence floor, and the pass was measured on pictures with that floor. With the packs installed, routing reads a page detected as a non-Latin script with that script's models, so PDF OCR changes too; the held-out check measures it.
- Routing by script stays the rule when the list is unset, when no listed model can read, when Tesseract cannot list its models, and on every Cloud cell, which ignores the list.
- `evermatter doctor` reports the models that read every picture and the installed models the list leaves out. It names each listed model that is not installed and where to put it.
- Pictures already processed keep their text. Rereading them is an owner-approved, previewed operation through the existing per-file reprocessing; this change lists it as a task.
- No new dependency, engine, budget or stored field.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `multilingual-recall`: adds the always-read list, its fallbacks and its doctor report. The script-routing requirement that `add-cloud-multimodal-processing` adds gains a carve-out for the list.

## Impact

- `src/exomem/ocr_models.py`: the always-read list and its use in `read_image`.
- `src/exomem/extract.py`: PDF pages keep routing by script.
- `src/exomem/doctor.py`: the `ocr.always_langs` check.
- `docs/deployment.md`: the setting and how to install the packs.
- Personal deployments: the owner installs the listed packs and sets the variable in the service environment.
- Each picture takes more Tesseract CPU than one routed pass, because every listed model reads it, in the background media worker.

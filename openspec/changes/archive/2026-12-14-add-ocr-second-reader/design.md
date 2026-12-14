## Context

`add-multilingual-ocr` lets a personal install read every picture with one combined Tesseract pass over a configured model list, the always-read pass. `OcrReading.split` then keeps the words at or above the word floor in `## Extracted text` and moves the rest to `## Low-confidence OCR`. The extraction engine label for image OCR is `tesseract`. The media worker stores it as `ocr-v1:<0|1>:<engine>` within 256 bytes.

The media worker runs jobs one at a time in a media child, which stays alive until it has been idle for a set time. Personal installs run that child without memory brakes or a job timeout.

Tesseract can read Japanese and Cyrillic photo text poorly. It can keep few of a photo's words above the floor, and it can read Japanese text as stray Latin letters. A person then cannot find the photo by its words.

Two kinds of run informed this design: screens on public multilingual benchmark pages, the tuning pages, and a cost check on a read-only copy of a real picture set. The screens compared readers, triggers and ways to combine two readers' text. The cost check measured the gate, the reader's time and its replacements. Their results are kept privately. This design states the rules that they informed. Task 1 applies the rules, and the held-out check and the load proof decide what ships.

The owner chose RapidOCR for Japanese and Russian, kept loaded in the worker, with a guard so that a few stray characters never replace text. Thai stays with Tesseract. The reader runs on personal installs only, never on Cloud.

## Goals / Non-Goals

**Goals:** make Japanese and Cyrillic picture text findable when the always-read pass reads it poorly, on a personal install that turns the second reader on. Keep Latin pictures, other scripts, PDF pages, video frames, Cloud and installs that do not turn it on unchanged.

**Non-Goals:** a second reader for Thai, Han without enough kana, Arabic, Devanagari or any other script; vertical Japanese; column-order repair; video scene frames; scanned PDF pages; hosted OCR; a GPU path; the second reader on Cloud; rereading completed pictures without the owner's yes.

## Decisions

1. **Tesseract reads first; the second reader reads each picture whose kept share is under a recogniser's threshold.** The always-read pass reads every picture, as it does today. The kept share is the number of words at or above the word floor divided by the number of words. Each recogniser has its own threshold in the pinned entry. When the pass read at least one word, the reader runs the detector and each enabled recogniser whose threshold is above the kept share.
   - The gate does not read Tesseract's script, because Tesseract can read poorly read Japanese text as Latin letters.
   - A picture with no word never goes to the second reader, so textless photos keep today's cost and text.
   - The gate uses the configured word floor, and the version token records the floor (decision 6).

   Task 1 sets each recogniser's threshold by this rule:
   1. Take the tuning pages of the recogniser's script whose replacement raised recall against the key.
   2. Leave out each page whose replacement raised recall by less than 0.1. A small gain does not pay for reading every picture whose kept share is as high as that page's. The replacements on the pages left are the gaining replacements, which decisions 3 and 4 also use.
   3. Set the threshold to the lowest value, on a grid of 0.05, above the kept share of every page left.

   Task 1.3 records the threshold that the rule gives for each recogniser. Task 1 records the gate rates on the copy privately, and task 4 measures what they cost.

2. **The second reader decides by its own script, and its text replaces Tesseract's.** Each recogniser that the gate selects reads the detected regions.
   - A recogniser's confident text is its regions that score at or above the region floor, in the detector's order, one region per line. The region floor is 0.5, the floor that the screens ran.
   - A recogniser is a candidate when its confident text is mostly in the script it declares.
   - A candidate may replace Tesseract's text only when the guard (decision 4) and Tesseract's own reading (decision 3) allow it.
   - Among the candidates that may replace, the one with the higher length-weighted mean score wins, and its confident text replaces Tesseract's kept text. When no candidate may replace, Tesseract's text stays.

   Replace, not append: two readers' text side by side would put both readers' misread words into search.

3. **Tesseract's own reading limits what each recogniser may replace.** The decision counts the scripts of Tesseract's whole reading, kept and withheld words together. A candidate may replace Tesseract's text only when that reading is mostly in the candidate's own script, mostly in a script that the entry lets that recogniser replace, or holds no letter.
   - The entry lists the replaceable scripts for each recogniser. Task 1 lists Latin for a recogniser only when all three conditions hold:
     - a tuning page of that recogniser's script that Tesseract read mostly as Latin has a gaining replacement (decision 1);
     - with the guard in place, the recogniser replaces no Latin tuning page and no tuning page of another script;
     - with the guard in place, no noise replacement over a Latin reading remains in the record of task 1.2 (decision 4).
   - Task 1.3 records, for each recogniser, which conditions hold and whether the recogniser may replace Latin.
   - A recogniser never replaces a reading in another enabled script. Cyrillic output never replaces a reading that is mostly Japanese.
   - Every other script is protected without a list: Han, Thai, Hangul and Greek, and letters in blocks that the script table does not declare, such as Arabic and Devanagari, which count as `other`. A Thai or Hindi picture that Tesseract reads in its own script keeps Tesseract's text, even when the Japanese-capable recogniser reads it as Japanese.

4. **A guard stops stray characters.** A candidate may replace Tesseract's text only when its confident text:
   - holds at least that recogniser's minimum number of letters in its script, and
   - has a length-weighted mean score at or above that recogniser's minimum score.

   A minimum score at or below the region floor removes nothing, because every confident region already scores at or above the floor.

   Task 1 sets each recogniser's guard from the copy of real pictures, with the tuning pages as a ceiling:
   1. Re-run the shared reader on the copy's pictures that pass the gate at the top of the threshold grid. Record, as numbers only, the letter count, script shares and score of each recogniser's confident text.
   2. A vision-model agent lane on the owner's own model subscription views each picture whose text a recogniser would replace. It does not see the readers' output, and it records each picture's main visible script privately. A would-be replacement is noise when the picture's visible text is not mostly in that recogniser's script.
   3. Set the minimum letter count to the smallest value within the ceiling for which some minimum score within the ceiling removes every noise replacement. Then set the minimum score to the smallest score within the ceiling that does so at that letter count.
   4. The ceiling holds each value at or below the largest value that keeps every gaining replacement on the tuning pages (decision 1). When no pair within the ceiling removes every noise replacement, the guard takes the ceiling, and task 1 records privately the noise that remains.

   The smallest values keep short real text, such as signs, labels and menus, which the target photos hold. Task 1 records privately how many of the copy's replacements the guard removes.

5. **One script count, in `text_scripts`.** `text_scripts` already declares the Unicode blocks that script reading uses. This change gives each block its ISO 15924 script code in that table and adds a letter count for each script there. `find_policy._letter_script` reads the same table instead of matching block names, and gives the same answers. The OCR decision therefore calls no ranking code.
   - The count reads letters only, so punctuation from the CJK blocks does not count.
   - The Japanese grouping follows ISO 15924 `Jpan`, which is Han plus Hiragana plus Katakana. A text counts as Japanese when kana make up at least the entry's kana share of its kana and Han letters. The code carries that standard as its one-line reason for registry C6.
   - Task 1 sets the kana share to half the lowest kana share in the key text of any Japanese tuning page. One stray kana, such as `ー` read for `一`, then does not make a Chinese reading Japanese.
   - A text whose kana fall below the kana share stays Han, and Latin is not an enabled script. Neither routes.

6. **The pinned entry holds the measured values; a setting only turns the reader on, off or narrower.** The `ocr-second-reader` entry in `media_models.json` holds:
   - the RapidOCR version that the proofs ran, and the SHA-256 of the two model files that the reader takes from its wheel;
   - the served artifact: the Cyrillic recogniser and its character list, each with a SHA-256, the source revision and the licence source;
   - for each recogniser: its script, threshold, guard values and replaceable scripts;
   - a `decision` group: the region floor, the kana share and the side limit;
   - the timeout and the thread count.

   These values are measured output, so a new value needs a new held-out check. `EXOMEM_OCR_SECOND_READER` takes `off`, `on` or a comma-separated list of the entry's script names. Unset means off. `on` enables every script that the entry ships. A list enables the named scripts that the entry ships, and the doctor warns for any other name.

   The reader computes the version token at run time. It is the first eight hex digits of a SHA-256 over the RapidOCR version, the model SHA-256 values, the recogniser and `decision` values, the enabled scripts and the word floor. The entry stores no token, so no copy can fall out of step. A change to any of these inputs changes the label, and a reread finds every picture that other values read.

7. **The reader: RapidOCR on ONNX Runtime, one detector pass, pinned model bytes.** RapidOCR, pinned at the version that the screens ran, reads on ONNX Runtime's CPU provider.
   - One detector pass (PP-OCRv6 small) finds the text regions. The Japanese-capable recogniser (PP-OCRv6 small multi) and the Cyrillic recogniser (PP-OCRv5 mobile cyrillic) read the same regions.
   - The RapidOCR wheel bundles the detector and the Japanese-capable recogniser, and the lock file pins the wheel's hash. The screens read these same files. Before it loads them, the reader checks each file's SHA-256 against the entry. When a file differs, the reader does not run, the picture keeps Tesseract's text, and the doctor names the file. The check stops values that were measured on other bytes from applying.
   - The wheel also bundles a text-direction classifier. The reader turns it off (`use_cls` false), as the screens did.
   - The Cyrillic recogniser is PaddlePaddle's official ONNX export, pinned by revision, the file that the screens read. `scripts/build-media-artifacts.py` packs it and its character list, taken from its `inference.yml`, into one served artifact. `media_models.ensure_media_model` acquires that artifact through the served-models path.
   - The reader passes every model and character-list path to RapidOCR, so RapidOCR never downloads a model.
   - PaddlePaddle publishes no Japanese-only ONNX recogniser.

8. **A warm reader process with limits that work on every platform.** The media child starts one reader process at the first gated picture and keeps it until the media child exits.
   - The reader process loads the models once and reads one picture at a time. The media child sends the path of the PNG that Tesseract read. The reader process returns each recogniser's regions as one JSON line, and the media child bounds its size and checks its shape.
   - The reader process exits when the media child closes its input.
   - A separate process gives the media child a stop that works on every platform: it kills the reader process. A call into ONNX Runtime or OpenCV cannot be interrupted inside one process. A native crash then ends the reader process, not the media child's job.

   The limits live in the pinned entry:
   - Timeout: the wall time for one picture. Task 1 sets it to at least three times the slowest read in its re-run on the copy.
   - Side limit: 2000 pixels on the longer side. This is RapidOCR's default `Global.max_side_len`, the value that the screens and the cost check ran. The reader sets it explicitly, so a RapidOCR default cannot change it.
   - Threads: two intra-op threads, as the screens ran.

   A timeout, a failed reader process or malformed output is a stop. The picture then completes with Tesseract's text and the `-stopped` label. The worker does not queue it again for that stop, so a hard picture costs at most one timeout each time it is processed. The next gated picture starts a new reader process.

   No region cap: the timeout already bounds a picture with many regions, and the side limit bounds the detector's memory. No data-segment limit: `RLIMIT_DATA` works only on Linux, and it counts private mappings, not the resident memory that matters on a personal machine. The load proof measures the reader process's peak resident memory instead.

9. **Where each text goes.** When the second reader replaces the text:
   - `## Extracted text` holds the winner's confident text, one region per line.
   - `## Low-confidence OCR` holds Tesseract's whole text, kept and withheld words together. No read text leaves the sidecar, and search reads none of Tesseract's words.
   - Regions under the region floor are dropped, because their score is on a different scale from Tesseract's.
   - `ocr_confidence` stays the mean word confidence of the always-read pass. The engine label tells a reader whose text the sidecar holds.
   - `ocr_text_available` reflects the stored text.

   The `automatic-media-processing` delta states this. It moves the rules for withheld words and for `ocr_confidence` into two requirements of their own, with no change in meaning. Each requirement then stays within the validator's length limit.

10. **Provenance rides the engine label; no payload field is added.** The OCR part of the engine label records the outcome of a gated picture:
    - `tesseract+rapidocr-<version>`: the second reader's text replaced Tesseract's.
    - `tesseract+rapidocr-<version>-kept`: the second reader read the picture, and Tesseract's text stayed.
    - `tesseract+rapidocr-<version>-stopped`: the read stopped.

    `<version>` is the version token from decision 6. A picture that the gate did not pass keeps `tesseract`. When the reader is on but cannot run, the label stays `tesseract` and the doctor names the cause. `ocr_facts._is_image_ocr_engine` reads the part before the first `+`, so every new label reads as image OCR, in this release and in earlier ones. A test proves that the longest label, with its `ocr-v1` prefix, fits 256 bytes. `OcrFacts.from_payload` stays closed, so no earlier release that accepts new fields is needed.

11. **What never goes to the second reader.**
    - Scanned PDF pages: their OCR keeps routing by script and keeps no confidence floor, so the gate has no meaning for them.
    - Video scene frames: the media worker passes the frame signal to image OCR, which is the `parent_media` field of the job's sidecar. A video holds many frames, and the proofs measured pictures.
    - Pictures that OCR routes by script: task 1 sets the thresholds on the always-read pass's output.

12. **Packaging, Cloud and platforms.** The `ocr-second-reader` extra pins RapidOCR at the screened version and requires ONNX Runtime, which other extras already lock. Its wheel carries the detector, the Japanese-capable recogniser and the classifier. The `media` service profile installs the extra, so a managed upgrade keeps it; installing it changes nothing until the setting turns the reader on. Cloud cells ignore the setting, and the Cloud image does not install the extra. The reader runs on every platform where the extra installs, and the doctor reports where it cannot.

## Reuse check

The closest options:

- **The always-read pass alone.** This is the baseline, and the reader-off arm of the held-out check.
- **RapidOCR (chosen).** A maintained package that runs PaddlePaddle's OCR models on ONNX Runtime, which the product already locks, without Torch. It reads text; it does not decide when to read or which text to keep.
- **ScriptMoE.** A research recogniser whose model code exists only in a demo Space, so the product would vendor it. It needs Torch.
- **PaddleOCR.** It runs the same model family and brings the PaddlePaddle framework as a dependency. RapidOCR runs the exported models without it.

The gap: the gate, the script decision, the guard, the reader process with its limits, and the label. They decide how Exomem stores OCR text, so no OCR package provides them.

The maintenance cost:

- One pinned package and its dependencies, OpenCV among them, in an optional extra.
- One served artifact: the Cyrillic recogniser and its character list, each with a SHA-256.
- The shared detector pass calls RapidOCR methods that are not public API: `_load_det_model`, `_load_rec_model`, `detect_and_crop`, `recognize_txt` and `build_final_output`. The exact pin holds them. The reader refuses to run on another RapidOCR version, and the doctor names the mismatch.
- A new pin of the package or of a model changes the output. It needs the tuning-page replay of task 2 and a new held-out check.
- No vendored code.

## Load target and budget

Target: a personal install with up to 100,000 pictures. OCR runs in the serialised background media worker, never in a request.

Task 4 checks this budget on a read-only copy of a real picture set, with the values from task 1, the scripts that passed task 3 and the local artifact. Rules 1 to 4 decide, and rule 5 only reports:

1. **Background time.** The mean added wall time for each picture, over all pictures in the copy, is at most 3 seconds. The added time is the second reader's own time in the media child: the gate, the read, a cold start of the reader process, and every stop. At the target size, 3 seconds a picture bounds a full reread to about 3.5 days of background time. The run reports the mean's 95% interval and the host's load.
2. **Search latency.** The paired statistic of the request-latency contract applies as written. At least 20 queries, each repeated 3 times, run in alternating windows while the worker reads the copy with the reader on and with it off. Each query's ratio is its median latency with the reader on over its median with the reader off. The rule takes a Student t interval over the log ratios and fails only when the interval's lower bound exceeds the contract's paired margin. The run also reports windows with the worker idle; they do not decide.
3. **Memory.** The reader process's peak resident memory over the run stays under 1 GiB. The copy includes its largest pictures by pixel count. The reader process records its peak resident memory so far after it loads each model, and after the detector and each recogniser read a picture. The stage after which that peak first reaches its final value sets the peak.
4. **Stops.** The observed share of second reads that stop is at most 2%, and its Clopper–Pearson 95% upper bound is at most 10%.
5. **Latin pictures, reported only.** The run reports the share of the copy's pictures whose visible text is mostly Latin and whose text was replaced, with its Clopper–Pearson 95% upper bound. It uses the private labels of task 1.2, and the vision-model agent lane of decision 4 labels any replaced picture that task 1.2 did not label. These labels and pictures also tuned the guard, so this check replays the tuning and does not decide. Held-out rule 6, on public Latin-text photos that task 1 never read, decides for Latin.

The run also reports the gate rate, the replace rate, the added time for each gated picture, the stops by cause and the number of reader-process starts.

Scanned PDF pages and video frames never go to the second reader, so their cost does not change. Scoped tests prove that neither starts the reader process.

When a rule of task 4 fails, the script that the record names for that rule leaves the entry, and task 4 runs again with the other scripts:
- Background time or search latency: the script whose recogniser accounts for more of the added time. Its share counts the detector's time on the pictures that only it read.
- Memory: the script whose recogniser sets the peak, when it loads or when it reads. When the detector sets the peak, dropping a script cannot fix it: task 4 fails for the reader as a whole.
- Stops: the script with the higher threshold, because a stopped read does not name a recogniser.

When no script remains, or the memory rule fails with the detector setting the peak, the pull request does not merge.

## Held-out check (before release, one run, one read)

An evaluator lane fixes this protocol and records it before the run, after task 1 has recorded the entry's values. Then the run happens once, and its result is read once.

1. **Instrument.** The product's image OCR at the commit to be released, with the local artifact, the always-read models and the extra. Four arms read every page: the reader off, Japanese alone, Cyrillic alone, and both scripts enabled. The arms are compared page by page. The arm with both scripts decides rule 7 only when both scripts pass rules 5 and 6; otherwise it is reported.
2. **Set.** Public pages that the tuning pages, the always-read screen and the always-read held-out run did not read:
   - at least eight source-page clusters each for Japanese, Cyrillic and simplified Chinese (HanS), digital and photographed, paired by source page;
   - at least eight source-page clusters each of Latin, Arabic, Devanagari and Thai pages;
   - Latin-text photos from a keyed public scene-text set that the evaluator names before the run, such as COCO-Text. The evaluator draws photos until at least 100 pass each arm's gate, and the run reports the count;
   - at least 100 photos of short Japanese text, such as signs, labels and menus, from a keyed public scene-text set that the evaluator names before the run. A Cyrillic stratum of the same kind joins when a keyed public set exists; otherwise the run states that short Cyrillic text is unmeasured;
   - 200 photos that people labelled as holding no text, from a public annotated set, none of them used by the always-read held-out run.

   Before the run, the evaluator confirms that the benchmark holds enough unspent source-page clusters for each of these scripts. When the Japanese photos include some whose key text holds kana below the entry's kana share, the run reports their count and recall difference apart. When they include none, the run states that kanji-heavy Japanese photos are unmeasured.
3. **Scorer.** The same recall and precision scorer as the always-read held-out check, on the text that search reads.
4. **Per-script judgement.** Each script is judged on its own arm, against the reader-off arm, by rules 5 and 6. Rule 7 is judged on the arm with every script that passed rules 5 and 6 enabled. When rule 7 fails there with two scripts, the script whose recogniser made more of the textless replacements leaves, and rule 7 is judged on the other script's own arm. A script that fails any rule leaves the shipped entry, and the scripts that pass ship. When no script passes, the pull request does not merge.
5. **Own-script rule.** On the script's own pages, and apart on its short-text photos, the arm beats the reader-off arm on recall. The 95% interval excludes zero, taken over source-page clusters for pages and over photos for the short-text stratum. The mean paired difference in precision is at least −0.03 in each, and its interval is reported.
6. **Other-scripts rule.**
   - No Latin page, Latin-text photo, Arabic, Devanagari or Thai page, or page of the other enabled script has its text replaced.
   - On HanS pages, no page whose text is replaced loses recall against its key.
7. **Textless photos rule.** The Clopper–Pearson 95% upper bound of the share of textless photos whose text is replaced is at most 5%. The run also reports how many of them pass the gate.

## Migration Plan

1. Release the code. Nothing changes until an owner installs the extra and turns on the reader.
2. On a personal install that uses the always-read list:
   1. Install the `ocr-second-reader` extra.
   2. Set `EXOMEM_OCR_SECOND_READER=on` in the service environment.
   3. Restart the service and run `evermatter doctor`. Expected result: `ocr.second_reader` passes and names the enabled scripts.
3. Completed pictures keep their text. When the always-read reread from `add-multilingual-ocr` has not run yet, combine the two rereads into one preview and one reread. Then:
   1. Select the candidates: completed pictures that are not scene frames, that hold stored OCR text, and whose label does not name the current version token or ends in `-stopped`. A sidecar with no stored OCR text had no word to gate.
   2. Before the owner's yes, read a seeded random sample of at most 300 candidates read-only in the background worker. Rerun the always-read pass and the second reader on each, and record whether its stored text would change.
   3. Show the owner the estimated number of pictures whose stored text would change, with its interval. That number is also the number of prior extraction pages that the reread writes. Show samples of the text before and after, and the estimated worker time for all candidates.
   4. After the owner's yes, read every candidate read-only, and reprocess in batches, through the existing `reprocess` media operation, only the pictures whose stored text would change. Expected result: each changed picture's prior extraction stays on its own prior extraction page, and no other picture gains one.

   A picture whose text does not change keeps its earlier label, so a later reread reads it again. That costs worker time, not pages.

Rollback: set the setting to `off` or remove the extra, then restart. A picture whose text was replaced keeps it until it is reprocessed, and its `## Low-confidence OCR` section keeps Tesseract's text. A release from before this change reads the new labels as image OCR.

## Risks for review

1. **Gain on real pictures is unknown.** No key exists for real pictures. The load proof counts gates and replacements and reports Latin replacements by viewing, but it does not score correct ones.
2. **Mixed pictures.** A replacement removes Tesseract's correct Latin words from search when the winning recogniser misses them. The precision rule bounds this on the held-out pages, and Tesseract's text stays in the withheld section.
3. **The kana share.** The kana share rests on the key text of a few Japanese source documents. A Chinese picture whose text quotes enough Japanese can still be replaced. A Japanese picture with little kana, such as a sign in kanji only, stays Han and keeps Tesseract's text. The held-out check measures kanji-heavy Japanese photos only when a keyed public set holds them.
4. **Arabic or Devanagari read as Latin letters.** Decision 3 protects these scripts only when Tesseract reads them in their own script. Where Latin is replaceable, only the guard and the kana share stand between a false Japanese reading and a replacement. Held-out rule 6 checks the unspent pages.
5. **Small tuning set.** The tuning pages are few for each script, and the selection rules take extreme values from them. The held-out check decides.
6. **RapidOCR internals.** The shared detector pass calls methods that RapidOCR does not publish as API. A RapidOCR upgrade can break them, so it needs a new pin and new proofs.
7. **Scale.** The cost grows with the number of pictures that the gate passes. The budget at 100,000 pictures assumes that the copy's gate rates hold for a larger set.
8. **Side limit.** Every picture whose longer side exceeds 2000 pixels is read at reduced size and can lose small text. A phone photo of 4000 by 3000 pixels, for example, exceeds it.
9. **Confidence on replaced pictures.** `ocr_confidence` describes Tesseract's pass, not the stored text. The label says which text is stored.
10. **Strict rule for other scripts.** One replaced Latin page or photo fails rule 6 for that script, even when its new text is better.
11. **Both scripts together.** Rules 5 and 6 judge each script alone. When both ship, the two recognisers compete on the same pictures. The both-scripts arm decides rule 7 and reports the rest.
12. **Vision-model labels.** The guard and the Latin count rest on labels from a vision model, which can be wrong. A label that calls real text noise raises the guard and blocks some short real text. The same labels tune the guard in task 1 and replay load rule 5 in task 4, so load rule 5 reports and does not decide. Held-out rule 6 decides for Latin on keyed public photos.
13. **Memory between pictures.** The warm reader process holds its models while the media child runs, also between gated pictures. It exits with the media child after the idle time.
14. **Readers not screened.** EasyOCR, PaddleOCR-VL and other readers that cover these scripts were not screened against the same pages.

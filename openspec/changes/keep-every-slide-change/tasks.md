## 1. Proving sets, key and baseline

- [ ] 1.1 Assemble the private presentation and ordinary-video sets outside the repository; split the presentation set into a tuning part and a held-out part before any run
- [ ] 1.2 Have an evaluator lane draw the seeded windows, state the frame count, and key slide changes from raw frames without the detector's output
- [ ] 1.3 Have an evaluator lane key search questions from slide text, from speech and from both, with a non-video control set
- [ ] 1.4 Measure detection on the current code: I-frame candidates per minute and the keyed changes no candidate reaches, recall at ceilings of 40, 80, 120, 160 and 240, precision, and frames per minute on the ordinary set
- [ ] 1.5 Measure a run on the current code: the 40-frame commit hold as the median of 5 interleaved runs, peak worker memory and CPU per video hour
- [ ] 1.6 Replay the search cases on the current code and record each "both" question that misses where its slide form and its speech form hit

## 2. The moment read (ships first)

- [ ] 2.1 Test the window: the matched-time order with a nearest-frame `scene_match_at`, a frame match alone, the time format's inverse, the start at 0, a hit without a matched time, a video of unknown length whose refusal names the plain retry, and the `say` bound with the longest tool names
- [ ] 2.2 Add the window to a video hit's `read_media` move, and the windowing rule for other hits to its `say`
- [ ] 2.3 Test the spoken lines: selection in a window, the line in progress, the cut, part pages, an untimed transcript, pending and failed processing, no transcript, and release at full, at excerpt level and withheld, with and without a transcript, plus one case on an exact-v4 vault
- [ ] 2.4 Return the spoken lines and their states on a windowed video read through the page reader and the page release gate, in file mode and in store mode; leave a Cloud cell's read unchanged
- [ ] 2.5 Measure a windowed video read before and after on a long video whose transcript has part pages
- [ ] 2.6 Regenerate the MCP schema fixtures, the tool-surface contract, the hosted renders and the ChatGPT pending digest for the read's new fields; `tests/test_mcp_schema_fidelity.py` and `tests/test_tool_surface_contract.py` pass
- [ ] 2.7 On real models, check that an agent follows a video hit's next action and reports the slide and the speech; include an untimed transcript, pending processing and a withheld page

## 3. Thresholds as configuration (ships first)

- [x] 3.1 Test the three threshold settings: environment over file over default, and a bad or out-of-range value
- [x] 3.2 Add the float setting reader and read the three threshold settings through it
- [x] 3.3 Test that a frame shows the time it names, by exact and by whole-millisecond time, in an indexed file at 29.97 frames per second and in a transport stream that starts late; that pictures keep the sound's clock when sound starts first; that a trimmed clip with reordered frames keeps its first shown frame and reads each later keyframe; and that samples on one keyframe yield one frame
- [x] 3.4 Read every sampled keyframe through one helper on the file's clock, and name each uniform sample by its decoded time (D8)

## 4. Budget, batches and re-detection (ships when the gate passes)

- [ ] 4.1a Settle how re-detection finds and replaces a frame stored before D8 with a wrong picture or a raw container time, its OCR text and its vector; amend D5, D6 and the `unchanged` scenario before task 4.3
- [ ] 4.1 Test the budget: the formula, the long presentation, the short video, the default ceiling, the limit and the exact-v4 capacity
- [ ] 4.2 Add the budget, the frames-per-minute and ceiling settings, and the exact-v4 capacity
- [ ] 4.3 Test the batches on a real media worker: 120 scenes hold at most one decode batch, commit in 3 holds, and admit a foreground save between holds; a failed later batch keeps the earlier frames; a changed video with 120 stored frames clears in 3 holds; a video with frames and no picture vectors gets vectors at its stored frame times, with no detection and no frame write; after a settings change, `backfill-media` adds frames at the stored vector times, keeps the vectors and removes none; a frame that `drop_reserved` skips causes no removal; exact-v4 commits one batch
- [ ] 4.4 Test an old frame set without video hashes: `backfill-media`, a startup scan, a job for a touched file and a replacement upload keep it; re-detection trashes only its unmatched, unlinked frames
- [ ] 4.5 Decode, encode and release frames in batches of 8; commit frames in batches of at most 40 by the add rule; clear a changed video's frames in holds of at most 40; complete a partial set at the stored vector times without detecting again; count a video done only when each picture-vector time has a frame
- [ ] 4.6 Outside exact-v4, pass no picture samples to `prepare_scene_frames` for a batch or an added subset; compare times as integer milliseconds through `frame_timestamp_ms`
- [ ] 4.7 Test re-detection: an unchanged set, a gained set with kept names, a linked frame that stays, a failed batch, a busy boundary, an interrupted job, a stopped replacement that it finishes, a video without frames, and the refusals on exact-v4 and with scene frames or picture search off
- [ ] 4.8 Add the `redetect-scenes` operation, its job and its status report
- [ ] 4.9 Regenerate the MCP schema fixtures, the tool-surface contract, the hosted renders and the ChatGPT pending digest for the new operation; describe it in the scaffold's media skill; `tests/test_mcp_schema_fidelity.py` and `tests/test_scaffold_no_leak.py` pass

## 5. Verification and delivery

- [ ] 5.1 Run the gate once on the held-out part for each candidate limit, and set the built-in frame limit to the largest candidate that passes
- [ ] 5.2 Run the latency proof on a generated vault at the load target where half the pages are frame pages at the limit, before and after
- [ ] 5.3 Replay the keyed search cases before and after, case by case with an interval
- [ ] 5.4 Add the face-scan cost per video at the limit to `add-face-search`'s cost estimate, from the measured CPU per video hour
- [ ] 5.5 Add a user note for the moment read, and one for the budget and re-detection that states the pages per video hour
- [ ] 5.6 After the first release and install, the owner follows a video hit's next action in claude.ai
- [ ] 5.7 After the second release and install, the owner raises the ceiling, re-detects one presentation, reads its status and asks a slide question in claude.ai

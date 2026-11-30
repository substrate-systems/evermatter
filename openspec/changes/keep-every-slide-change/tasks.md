## 1. Proving sets, key and baseline

- [ ] 1.1 Assemble the private presentation and ordinary-video sets outside the repository; split the presentation set into a tuning part and a held-out part before any run
- [ ] 1.2 Have an evaluator lane draw the seeded windows, state the frame count, and key slide changes from raw frames without the detector's output
- [ ] 1.3 Have an evaluator lane key search questions from slide text, from speech and from both, with a non-video control set
- [ ] 1.4 Measure detection on the current code: recall at ceilings of 40, 80, 120, 160 and 240, precision, and frames per minute on the ordinary set
- [ ] 1.5 Measure a run on the current code: the 40-frame commit hold, peak worker memory and CPU per video hour
- [ ] 1.6 Replay the search cases on the current code and record each "both" question that misses where its slide form and its speech form hit

## 2. The moment read (ships first)

- [ ] 2.1 Test the window: the matched-time order, the time format's inverse, the start at 0, and a hit without a matched time
- [ ] 2.2 Add the window to a video hit's `read_media` move
- [ ] 2.3 Test the spoken lines: selection in a window, the line in progress, the cut, part pages, an untimed transcript, and release at full, at excerpt level and withheld, plus one case on an exact-v4 vault
- [ ] 2.4 Return the spoken lines on a windowed video read through the page reader and the page release gate, in file mode and in store mode; leave a Cloud cell's read unchanged
- [ ] 2.5 Measure a windowed video read before and after on a long video whose transcript has part pages
- [ ] 2.6 On real models, check that an agent follows a video hit's next action and reports the slide and the speech; include an untimed transcript and a withheld page

## 3. Thresholds as configuration (ships first)

- [ ] 3.1 Test the three threshold settings: environment over file over default, and a bad or out-of-range value
- [ ] 3.2 Add the float setting reader and read the three threshold settings through it

## 4. Budget and re-detection (after the linear frame commit)

- [ ] 4.1 Confirm that the linear frame commit has merged; start this group only then
- [ ] 4.2 Test the budget: the formula, the long presentation, the short video, the default ceiling, the limit and the exact-v4 capacity
- [ ] 4.3 Add the budget, the frames-per-minute and ceiling settings, and the exact-v4 capacity
- [ ] 4.4 Decode, encode and release representative frames in bounded batches; pass encoded JPEGs to `prepare_scene_frames`
- [ ] 4.5 Test re-detection: an unchanged set, a replaced set, a busy boundary, an interrupted job, a video without frames, and the exact-v4 refusal
- [ ] 4.6 Add the `redetect-scenes` operation, its job and its status report

## 5. Verification and delivery

- [ ] 5.1 Run the gate once on the held-out part for each candidate limit, and set the built-in frame limit to the largest candidate that passes
- [ ] 5.2 Run the latency proof on a generated vault at the load target with 10,000 frame pages at the limit, before and after
- [ ] 5.3 Replay the keyed search cases before and after, case by case with an interval
- [ ] 5.4 Add the face-scan cost per video at the limit to `add-face-search`'s cost estimate, from the measured CPU per video hour
- [ ] 5.5 Add a user note for the moment read, and one for the budget and re-detection
- [ ] 5.6 After the first release and install, the owner follows a video hit's next action in claude.ai
- [ ] 5.7 After the second release and install, the owner raises the ceiling, re-detects one presentation, reads its status and asks a slide question in claude.ai

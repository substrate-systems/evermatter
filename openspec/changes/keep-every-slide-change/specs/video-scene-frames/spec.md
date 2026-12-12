## MODIFIED Requirements

### Requirement: Visual-Change Scene Detection

With scene frames enabled, the system SHALL choose a video's CLIP keyframes by anchor-based visual-change detection with a minimum scene duration. Detection SHALL read I-frame metrics only: an average hash and a grayscale histogram. Each scene SHALL contribute the frame nearest its temporal midpoint. Above the scene budget, the weakest boundaries SHALL merge first. The worker SHALL hold a bounded batch of decoded frames. Detection SHALL use only PyAV, Pillow and numpy.

#### Scenario: Slide change becomes a scene boundary

- **WHEN** a screen recording contains a hard visual change (e.g. a slide flip) and scene frames are enabled
- **THEN** a scene boundary is detected at that change and the resulting scenes' representative timestamps carry the video's CLIP vectors

#### Scenario: Talking-head video yields few scenes

- **WHEN** a video is visually static (jittering near-duplicate frames) for its whole duration
- **THEN** detection yields a single scene rather than fragmenting on jitter

#### Scenario: Flicker does not fragment scenes

- **WHEN** a visual change reverts within the minimum scene duration (A→B→A flicker or a fade)
- **THEN** the boundaries merge and at most one scene boundary results

#### Scenario: Cap merges weakest boundaries

- **WHEN** more scenes are detected than the video's scene budget
- **THEN** adjacent scenes with the smallest boundary change scores merge until the budget is met, preserving the strongest boundaries

#### Scenario: Fallback to uniform sampling

- **WHEN** the metrics pass fails, the duration is unknown, or too few I-frame candidates decode
- **THEN** the existing uniform seek-sampling path supplies the candidates and processing completes as today

#### Scenario: Decoded frames stay bounded

- **WHEN** a video yields 120 scenes
- **THEN** the worker holds at most one batch of decoded frames at a time, and each scene still gets its vector and its stored frame

### Requirement: Soft-Fail Degradation

The scene-frame path SHALL soft-fail. A frame-write failure (unwritable directory, encode error) SHALL be logged and MUST NOT prevent the video's CLIP vectors from being indexed; a total detection failure SHALL fall back to the uniform sampler. Scene processing SHALL only run when the CLIP path is available (`EVERMATTER_DISABLE_CLIP` unset and CLIP importable). A detection setting that is unparseable or outside its valid range SHALL fall back to its built-in default.

#### Scenario: Frame write fails but vectors persist

- **WHEN** writing scene JPEGs fails while scene frames are enabled
- **THEN** the failure is logged, the video's scene-aware CLIP vectors are still upserted, and the worker does not raise

#### Scenario: Unparseable tuning value falls back

- **WHEN** a detection setting holds a non-numeric value
- **THEN** the built-in default is used and processing proceeds

## ADDED Requirements

### Requirement: Scene Budget Follows Video Length

A video's scene budget SHALL be the larger of the keyframe cap and its minutes times the configured frames per minute. The budget SHALL NOT exceed the configured ceiling. The ceiling SHALL default to the keyframe cap, and a ceiling above the built-in frame limit SHALL be read as that limit. On an exact-v4 vault the budget SHALL NOT exceed the catalog's picture-sample capacity for one item.

#### Scenario: A long presentation keeps its slide changes

- **WHEN** a 60-minute recording holds 80 distinct slides, each shown for at least 20 seconds
- **AND** the install sets 2 frames per minute and a ceiling of 120, within the frame limit
- **THEN** 80 scenes are kept, one per slide

#### Scenario: A short video keeps the keyframe cap

- **WHEN** a 15-minute video yields 55 detected scenes, with a keyframe cap of 40, 2 frames per minute and a ceiling of 120
- **THEN** the budget is 40 and 40 scenes are kept

#### Scenario: A default install keeps the keyframe cap

- **WHEN** no ceiling is configured, the keyframe cap is 40, and a 90-minute video yields 70 detected scenes
- **THEN** 40 scenes are kept

#### Scenario: A ceiling above the limit is read as the limit

- **WHEN** an install sets the ceiling to 500 and the built-in frame limit is 120
- **THEN** the ceiling in force is 120

#### Scenario: An exact-v4 vault keeps the catalog's capacity

- **WHEN** an exact-v4 vault's ceiling is 120 and its catalog holds 40 picture samples for one item
- **AND** a 90-minute video yields 70 detected scenes
- **THEN** 40 scenes are kept

### Requirement: Detection Settings Are Configuration

Each detection setting SHALL be read from its environment variable, then from the install's configuration file, then from its built-in default. The settings SHALL be the change threshold, the histogram threshold, the minimum scene length, the frames per minute and the ceiling. A changed setting SHALL apply to videos processed after the change and SHALL NOT re-process a stored video.

#### Scenario: An install tunes its own detection

- **WHEN** an install's configuration file sets the histogram threshold to 0.2 and no environment variable sets it
- **THEN** that install's detector uses 0.2, and another install without the setting uses the default

#### Scenario: The environment wins over the file

- **WHEN** the environment sets the minimum scene length to 6 and the configuration file sets it to 3
- **THEN** the detector uses 6

#### Scenario: A stored video is left as it was

- **WHEN** a detection setting changes after a video was processed
- **THEN** that video's frames are unchanged until the owner re-detects it

### Requirement: Owner Re-Detection Of Stored Videos

The media command SHALL offer a `redetect-scenes` operation that queues one job per named video. A job whose detected frame names equal the stored names SHALL write nothing. Otherwise the job SHALL replace the video's picture vectors and frame set from one detection pass, and SHALL report the frame count before and after. A job that cannot commit SHALL keep the stored frames and retry. An exact-v4 vault SHALL refuse the operation before any change.

#### Scenario: A stored presentation gains its slides

- **WHEN** a video holds 40 stored frames, the install's ceiling is now 120, and the owner re-detects it
- **THEN** the job reports 40 frames before and the new count after, and the video's frames folder holds only the new frame set and its pages

#### Scenario: An unchanged video is left alone

- **WHEN** the owner re-detects a video whose detected frame names equal its stored names
- **THEN** the job reports `unchanged`, and no file, page or vector changes

#### Scenario: A busy vault delays the job

- **WHEN** the job cannot take the vault boundary
- **THEN** the stored frames stay, and the job runs again later instead of reporting done

#### Scenario: An interrupted job runs again

- **WHEN** media jobs run in process mode and the service stops after the job cleared the stored frames and before it wrote the new ones
- **THEN** the job returns to the queue and writes the new set on its next run

#### Scenario: An exact-v4 vault refuses

- **WHEN** the owner re-detects a video on an exact-v4 vault
- **THEN** the operation refuses with its reason, queues nothing, and the stored frames stay

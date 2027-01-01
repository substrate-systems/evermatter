## MODIFIED Requirements

### Requirement: Visual-Change Scene Detection

With scene frames enabled, the system SHALL choose a video's CLIP keyframes by anchor-based visual-change detection with a minimum scene duration. Detection SHALL compare I-frames by an average hash and a grayscale histogram, or fall back to uniform sampling. Each scene SHALL contribute the frame nearest its temporal midpoint. Above the scene budget, the weakest boundaries SHALL merge first. The worker SHALL hold a bounded batch of decoded frames. Detection SHALL use only PyAV, Pillow and numpy.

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

### Requirement: Persisted Scene Frames

The system SHALL persist a representative JPEG per detected scene, at a bounded size, in `<video-filename>.frames/` beside the video, named `scene-<NNN>-t<ms>ms.jpg`. Each frame's markdown sidecar SHALL carry `media_type: image`, `evidence_file`, `extracted_by: pending`, `parent_media` and `frame_ts` in seconds. Frames SHALL be ordinary vault files that `get`, `list_directory`, `audit` and `/download` reach. Outside owner re-detection, processing SHALL remove only frames of earlier video bytes.

#### Scenario: Frames and sidecars are written per scene

- **WHEN** a video is processed with scene frames enabled and N scenes are detected
- **THEN** N JPEGs and N sidecars exist in the video's `.frames/` directory, each sidecar
  pointing at its JPEG via `evidence_file` and at the video via `parent_media` with its
  `frame_ts`

#### Scenario: Re-processing replaces owned frames

- **WHEN** a video's bytes change and it is re-processed (re-upload or backfill)
- **THEN** the frames that name the earlier bytes are removed with their sidecars before the new
  set is written, frames without a video hash stay, and removed sidecars are purged from the text index

#### Scenario: Processing again keeps frames of the current bytes

- **WHEN** a video whose stored frames name its current bytes is processed again
- **THEN** no stored frame is removed, and only picture-vector times without a frame gain one

### Requirement: Soft-Fail Degradation

The scene-frame path SHALL soft-fail. A frame-write failure (unwritable directory, encode error) SHALL be logged and MUST NOT prevent the video's CLIP vectors from being indexed; a total detection failure SHALL fall back to the uniform sampler. Scene processing SHALL only run when the CLIP path is available (`EVERMATTER_DISABLE_CLIP` unset and CLIP importable). A detection setting that is unparseable or outside its valid range SHALL fall back to its built-in default.

#### Scenario: Frame write fails but vectors persist

- **WHEN** writing scene JPEGs fails while scene frames are enabled
- **THEN** the failure is logged, the video's scene-aware CLIP vectors are still upserted, and the worker does not raise

#### Scenario: Unparseable tuning value falls back

- **WHEN** a detection setting holds a non-numeric value
- **THEN** the built-in default is used and processing proceeds

### Requirement: Idempotent Backfill

With scene frames enabled, `backfill-media` SHALL regenerate scene frames and scene-aware vectors for a video without a frame of its current bytes, including videos indexed by the earlier uniform sampler. A set SHALL be complete only when the video has picture vectors and each vector time has a frame. Without detecting again, it SHALL encode missing vectors at stored frame times and add missing frames at vector times. It SHALL skip complete sets. A dry run SHALL name the pending scene work.

#### Scenario: Legacy video is upgraded once

- **WHEN** `backfill-media` runs twice with scene frames enabled over a video indexed by the old
  uniform sampler with no persisted frames
- **THEN** the first run writes frames and replaces the video's ClipIndex rows with scene-aware
  ones, and the second run makes no changes

#### Scenario: An old frame set without video hashes is kept

- **WHEN** a video's stored frames carry no video hash, and `backfill-media`, a startup scan or a job for a touched file processes it
- **THEN** those frames stay as frames of the current bytes, and the job only adds frames at stored vector times without one

#### Scenario: Lost picture vectors are rebuilt from the stored frames

- **WHEN** a video's frames name its current bytes, its picture vectors are missing, and the startup scan or `backfill-media` processes it
- **THEN** the job stores vectors at the stored frame times, detects nothing, writes no frame, and the video then counts as complete

#### Scenario: A partial frame set is completed

- **WHEN** a video's frame commit stopped after its first batch, a detection setting then changed, and `backfill-media` runs with scene frames enabled
- **THEN** the frames from the first batch stay with their names and pages, each other stored picture-vector time gains a frame, the vectors stay as stored, and a second run makes no changes

### Requirement: On at Home, Off in a Cell Unless Set

Scene detection and frame persistence SHALL run on a personal server unless `EVERMATTER_VIDEO_SCENE_FRAMES`, or the config key `video_scene_frames`, turns them off. A Cloud or hosted cell SHALL run them only when the setting is on. The environment SHALL win over the config file, and an empty variable SHALL count as not set. When they are off, video CLIP indexing SHALL use the uniform sampler, whose keyframes name the time of the frame they decoded, no files SHALL be written, and no `find` hit SHALL carry a scene frame.

#### Scenario: Flag unset leaves the video path unchanged

- **WHEN** a Cloud cell processes a video with `EVERMATTER_VIDEO_SCENE_FRAMES` unset
- **THEN** the uniform sampler selects the keyframes, its ClipIndex rows hold their decoded times, and no
  `.frames/` directory is created

#### Scenario: A person saves a video at home

- **WHEN** a personal server with no setting processes a newly saved video
- **THEN** it keeps one picture for each scene up to the limit, and the text on it becomes findable

#### Scenario: The picture search is missing
- **WHEN** a video is saved on a server whose picture search is off or not installed
- **THEN** no scene is detected and no scene picture is written

#### Scenario: A saved video moves to another path
- **WHEN** Evermatter moves a video, renames it, or recovers it from Trash
- **THEN** its scene pictures are made again at the new path without a restart
- **AND** no picture vector stays at the old path
- **AND** the old pictures of a moved video go to Trash with their pages, or are deleted in Sources and Evidence

#### Scenario: The owner turns it off

- **WHEN** the variable or the config key says `0`, `false`, `no` or `off`
- **THEN** no scene picture is made

#### Scenario: The config file cannot be read

- **WHEN** the setting is not in the environment, and the config file cannot be read
- **THEN** no scene picture is made, because the file may say `off`

#### Scenario: A video that was saved earlier

- **WHEN** a server starts with the new default and a saved video is already in the picture index
- **THEN** the video is not processed again
- **AND** its recovery from Trash does not wait for scene pictures

## ADDED Requirements

### Requirement: Scene Budget Follows Video Length

A video's scene budget SHALL be the larger of the keyframe cap and the smaller of the ceiling and its minutes times the frames per minute. The keyframe cap SHALL be 40 unless `EVERMATTER_MAX_VIDEO_KEYFRAMES` sets it. The ceiling SHALL default to the keyframe cap, and a ceiling above the built-in frame limit SHALL be read as that limit. On an exact-v4 vault the budget SHALL NOT exceed the catalog's picture-sample capacity for one item.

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

#### Scenario: A keyframe override above the limit keeps its budget

- **WHEN** an install sets `EVERMATTER_MAX_VIDEO_KEYFRAMES` to 300, sets no ceiling, and the built-in frame limit is 120
- **THEN** a 10-minute video's budget is 300, as today

#### Scenario: A ceiling above the limit is read as the limit

- **WHEN** an install sets the ceiling to 500 and the built-in frame limit is 120
- **THEN** the ceiling in force is 120

#### Scenario: An exact-v4 vault keeps the catalog's capacity

- **WHEN** an exact-v4 vault's ceiling is 120 and its catalog holds 40 picture samples for one item
- **AND** a 90-minute video yields 70 detected scenes
- **THEN** 40 scenes are kept

### Requirement: Frames Commit In Bounded Batches

Outside an exact-v4 vault, the system SHALL commit a video's frames in batches of at most 40 frames, each in its own hold of the vault boundary. A commit SHALL add a frame for each picture-vector time without one and SHALL NOT remove a stored frame of the video's current bytes. The system SHALL remove frames of earlier video bytes in holds of at most 40 frames before the first batch. An exact-v4 vault SHALL commit a video's frames in one batch.

#### Scenario: A long video commits in several holds

- **WHEN** a file-mode vault commits 120 frames for one video
- **THEN** the frames commit in 3 batches, each in its own hold, and a foreground save can commit between two batches

#### Scenario: A failed later batch keeps the earlier frames

- **WHEN** a video's second batch fails to commit
- **THEN** the first batch's frames stay, and the video does not count as done

#### Scenario: A changed video clears in bounded holds

- **WHEN** a file-mode vault processes a video whose 120 stored frames name its earlier bytes
- **THEN** the worker removes them in 3 holds before the first new batch, and a foreground save can commit between two holds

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

### Requirement: Keyframes Show The Time They Name

Each keyframe that the system indexes or stores from a video SHALL name the time of the frame it decoded, counted from the start of the file. A scene's keyframe SHALL be the frame at that scene's representative time, and a read by a stored frame's time SHALL return that frame's picture. Uniform samples that decode to one frame SHALL yield one keyframe.

#### Scenario: A slide keeps its own picture

- **WHEN** a 29.97 frames-per-second recording shows a different slide in each keyframe interval and is processed with scene frames enabled
- **THEN** each stored frame shows the slide on screen at the time the frame names

#### Scenario: A stored time reads the same picture

- **WHEN** a stored frame's time, in whole milliseconds, is used to decode its video again
- **THEN** the decoded picture is that frame's own, not the keyframe before it

#### Scenario: A recording that starts late

- **WHEN** a transport stream's first video timestamp is far above zero and the recording is processed
- **THEN** its keyframe times count from the start of the file, and each keyframe shows the picture at its time

#### Scenario: Sound starts before the first picture

- **WHEN** a clip's sound starts at 0 and its first picture at 4 seconds
- **THEN** its first keyframe names 4 seconds, so its pictures and its transcript keep one clock

#### Scenario: A uniform sample names the frame it got

- **WHEN** the uniform sampler asks for a time between two keyframes
- **THEN** the keyframe names the earlier keyframe's time, whose picture it holds

#### Scenario: A video with one keyframe

- **WHEN** every uniform sample of a video decodes to the same frame
- **THEN** the video has one keyframe and one picture vector

### Requirement: Owner Re-Detection Of Stored Videos

The media command SHALL offer a `redetect-scenes` operation that queues one job per named video. A job SHALL first remove frames that name earlier video bytes, as a replacement does. It SHALL keep each other frame whose time a detected scene has, add the other detected times, and only then trash each unmatched frame that no page links to. A job whose detected times equal the stored times SHALL write nothing. It SHALL refuse on exact-v4, or when scene frames or picture search are off.

#### Scenario: A stored presentation gains its slides

- **WHEN** a video holds 40 stored frames, the install's ceiling is now 120, and the owner re-detects it
- **THEN** the stored frames at detected times keep their names and pages, the other detected times gain frames, and the unmatched frames move to the trash
- **AND** the job reports the frames kept, added and trashed

#### Scenario: A linked frame stays

- **WHEN** a page links to a stored frame whose time detection no longer keeps, and the owner re-detects the video
- **THEN** that frame and its page stay, and the job names it

#### Scenario: An unchanged video is left alone

- **WHEN** the owner re-detects a video whose detected frame times equal its stored frame times
- **THEN** the job reports `unchanged`, and no file, page or vector changes

#### Scenario: A failed commit removes nothing

- **WHEN** a batch of added frames fails to commit
- **THEN** every stored frame stays, and the job reports the failure instead of done

#### Scenario: A busy vault delays the job

- **WHEN** the job cannot take the vault boundary
- **THEN** the stored frames stay, and the job runs again later instead of reporting done

#### Scenario: An interrupted job runs again

- **WHEN** media jobs run in process mode and the service stops after the job committed some added frames
- **THEN** the job returns to the queue, keeps those frames, adds the rest and then trashes the unmatched frames

#### Scenario: A stopped replacement is finished

- **WHEN** some stored frames name earlier bytes of the video, and the owner re-detects it in store mode
- **THEN** the job removes those frames in holds of at most 40, writes the frames for the current bytes, and reports `replaced`

#### Scenario: An exact-v4 vault refuses

- **WHEN** the owner re-detects a video on an exact-v4 vault
- **THEN** the operation refuses with its reason, queues nothing, and the stored frames stay

#### Scenario: Scene frames off refuses

- **WHEN** the owner re-detects a video while scene frames or picture search are off
- **THEN** the operation refuses with its reason and queues nothing

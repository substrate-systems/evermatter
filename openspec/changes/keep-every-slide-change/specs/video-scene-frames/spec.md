## MODIFIED Requirements

### Requirement: Visual-Change Scene Detection

With scene frames enabled, the system SHALL choose a video's CLIP keyframes by anchor-based visual-change detection with a minimum scene duration. Detection SHALL compare I-frames by an average hash, a grayscale histogram and a tile grid, or fall back to uniform sampling. Each scene SHALL contribute the frame nearest its temporal midpoint. Above the scene budget, the weakest boundaries SHALL merge first. The worker SHALL hold a bounded batch of decoded frames. Detection SHALL use only PyAV, Pillow and numpy.

#### Scenario: Slide change becomes a scene boundary

- **WHEN** a screen recording contains a hard visual change (e.g. a slide flip) and scene frames are enabled
- **THEN** a scene boundary is detected at that change and the resulting scenes' representative timestamps carry the video's CLIP vectors

#### Scenario: Talking-head video yields few scenes

- **WHEN** a video is visually static (jittering near-duplicate frames) for its whole duration
- **THEN** detection cuts no boundary on the jitter, and the video's other frames come only from the maximum gap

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

The system SHALL persist a bounded JPEG per detected scene in `<video-filename>.frames/` beside the video, named `scene-<NNN>-t<ms>ms.jpg`. Each frame's sidecar SHALL carry `media_type: image`, `evidence_file`, `extracted_by: pending`, `parent_media`, `frame_ts` in seconds and `frame_clock: file`, which states that the frame holds the picture of the time it names. Frames SHALL be ordinary vault files that `get`, `list_directory`, `audit` and `/download` reach. A frame SHALL lose its picture only when its JPEG is missing, and processing other than re-detection SHALL trash no frame.

#### Scenario: Frames and sidecars are written per scene

- **WHEN** a video is processed with scene frames enabled and N scenes are detected
- **THEN** N JPEGs and N sidecars exist in the video's `.frames/` directory, each sidecar
  pointing at its JPEG via `evidence_file` and at the video via `parent_media` with its
  `frame_ts` and `frame_clock: file`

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

#### Scenario: A rebuild meets a time the video does not show

- **WHEN** a video's picture vectors are missing and one stored frame is named in raw container time past the video's end
- **THEN** that time gets no vector, the other times get theirs, and the video gets the verdict "needs re-detection" for the hash its page records
- **AND** `status` reports the verdict, the video's page and job keep their states, and the startup scan does not queue the video again in process or inline mode

#### Scenario: A partial frame set is completed

- **WHEN** a video's frame commit stopped after its first batch, a detection setting then changed, and `backfill-media` runs with scene frames enabled
- **THEN** the frames from the first batch stay with their names and pages, each other stored picture-vector time gains a frame, the vectors stay as stored, and a second run makes no changes

#### Scenario: A frame whose picture is missing is kept and reported

- **WHEN** one stored frame's page remains and its JPEG is missing, and `backfill-media` runs with scene frames enabled or a job processes the video
- **THEN** no frame is added and no page moves to the trash
- **AND** `status` for the video names that frame without a picture and reports `needs_redetection: true`
- **AND** once a finished re-detection kept that frame, because a page links to it or its time no longer decodes, `status` still names it but no longer reports `needs_redetection` for it

#### Scenario: An evicted frame keeps its picture

- **WHEN** the media store evicted one stored frame's JPEG, and a job, `backfill-media` or a re-detection at unchanged settings runs
- **THEN** the frame counts as holding its picture: nothing is added or trashed, and `status` names no frame without a picture
- **AND** a frame whose state cannot be read, or whose page names an object in a store this process cannot see, counts as holding its picture too

### Requirement: Default-Off and Byte-Identical When Unset

Scene detection and frame persistence SHALL change no behavior unless `EVERMATTER_VIDEO_SCENE_FRAMES` is set. With the flag unset, video CLIP indexing SHALL use the uniform sampler, whose keyframes name the time of the frame they decoded. No files SHALL be written, and no `find` hit SHALL carry a scene frame.

#### Scenario: Flag unset leaves the video path unchanged

- **WHEN** a video is processed with `EVERMATTER_VIDEO_SCENE_FRAMES` unset
- **THEN** the uniform sampler selects the keyframes, its ClipIndex rows hold their decoded times, and no
  `.frames/` directory is created

### Requirement: Find Groups Frames Under the Parent Video

`find` SHALL collapse scene-frame candidates into the parent video's hit before rank fusion, so a video yields at most one hit. The hit SHALL carry `scene_frame`, the shown frame's path, and `scene_match_at`, its time (mm:ss). A frame that a lexical lane folded in SHALL be shown over the picture match only when its own text holds every query word as a whole stemmed token, without the tag paragraph in a picture search. A frame whose parent video is gone SHALL surface as a standalone image hit. In store mode, a withheld frame SHALL lend its video no match.

#### Scenario: One hit per video

- **WHEN** a query matches the OCR text of several frames of the same video
- **THEN** exactly one hit is returned — the parent video's sidecar — carrying the best-matching
  frame's `scene_frame` and `scene_match_at`, and no frame sidecar appears as its own hit

#### Scenario: Cross-lane fusion counts the video once

- **WHEN** the same video matches both via its own CLIP vectors and via a frame's OCR text
- **THEN** the collapsed candidate fuses as one video across lanes and the parent's best score
  per lane is kept

#### Scenario: Words shown on screen keep their frame

- **WHEN** BM25 or the keyword lane folds in a frame page of a video whose text holds every query word
- **AND** the picture lane matches the video at another time
- **THEN** the hit's `scene_frame` is that frame page's frame

#### Scenario: The picture match replaces a frame that the text vectors chose

- **WHEN** a search matches a video's picture at one time, and the vector lane folds in a frame page at another time because its words are near the query
- **AND** no frame page that a lexical lane folded in holds every query word
- **THEN** the hit's `scene_frame` is the stored frame nearest the picture match's time
- **AND** `scene_match_at` names that frame's time

#### Scenario: A weak word match does not choose the picture

- **WHEN** BM25 folds in a frame of a video whose text holds some query words but not all of them, even as its best page of that video
- **AND** the picture lane matches the video at another time
- **THEN** the hit's `scene_frame` is the stored frame nearest the picture match's time

#### Scenario: A slide dense with text does not beat the picture match

- **WHEN** a search for "red car on bridge" folds in a frame whose text reads "credit card money from Cambridge"
- **AND** the picture lane matches the video at another time
- **THEN** the hit's `scene_frame` is the stored frame nearest the picture match's time

#### Scenario: Tag words do not keep a frame in a picture search

- **WHEN** a search restricted to video folds in a frame that holds one query word only in its tag paragraph
- **AND** the picture lane matches the video at another time
- **THEN** the hit's `scene_frame` is the stored frame nearest the picture match's time

#### Scenario: A partial word match alone keeps its frame

- **WHEN** only BM25 finds a video, through a frame whose text holds some query words but not all of them
- **THEN** the hit's `scene_frame` is that frame

#### Scenario: A word inside the transcript text chooses no frame

- **WHEN** only BM25 finds a video, through a frame whose text holds some query words but not all of them
- **AND** the video's timed transcript holds the first query word, with no passage match and no matched vector chunk
- **THEN** the hit's `scene_frame` is that frame, not the frame nearest the transcript line

#### Scenario: A speech match without another match

- **WHEN** only a passage match in its timed transcript finds a video that has stored frames
- **THEN** the hit's `scene_frame` is the stored frame nearest the speech match's time

#### Scenario: Orphan frame degrades gracefully

- **WHEN** a scene frame's `parent_media` target no longer exists
- **THEN** the frame surfaces as a standalone image hit

#### Scenario: A withheld frame lends its video no match

- **WHEN** in store mode a filtering caller may see a video but not its scene frame, and a query
  matches only the frame's OCR text
- **THEN** the video does not rank for that caller, as on the vault without the withheld frame
- **AND** no hit carries the frame's path or text

## ADDED Requirements

### Requirement: Scene Budget Follows Video Length

A video's scene budget SHALL be max(keyframe cap, min(ceiling, minutes × frames per minute)). Detection SHALL keep every boundary that its rules find, up to that budget. The keyframe cap SHALL be 40 unless `EVERMATTER_MAX_VIDEO_KEYFRAMES` sets it. The ceiling SHALL bound a video's detected, gap and deeper-pass frames; only linked frames, and others until the next re-detection, can exceed it. On exact-v4 the budget SHALL NOT exceed the catalog's picture-sample capacity for one item.

#### Scenario: A long presentation keeps its slide changes

- **WHEN** a 60-minute recording holds 80 distinct slides, each shown for at least 20 seconds
- **AND** the install keeps the default of 2 frames per minute and the default ceiling
- **THEN** the budget is 120, and 80 scenes are kept, one per slide

#### Scenario: A long busy video keeps hundreds of frames

- **WHEN** a 180-minute stream yields 900 detected boundaries, at 6 frames per minute and the default ceiling of 1,000
- **THEN** the budget is 1,000, and every boundary is kept

#### Scenario: A short video keeps the keyframe cap

- **WHEN** a 15-minute video yields 55 detected scenes, at 2 frames per minute
- **THEN** the budget is 40 and 40 scenes are kept

#### Scenario: A video with few changes keeps few frames

- **WHEN** a 90-minute video yields 12 detected scenes
- **THEN** 12 scenes are kept, and the other frames come only from the maximum gap

#### Scenario: The ceiling binds

- **WHEN** an install sets the ceiling to 200 and a 120-minute video at 6 frames per minute yields 500 detected scenes
- **THEN** the weakest boundaries merge until 200 scenes remain, and no gap frame is added beyond 200 frames

#### Scenario: An exact-v4 vault keeps the catalog's capacity

- **WHEN** an exact-v4 vault's catalog holds 40 picture samples for one item
- **AND** a 90-minute video yields 70 detected scenes
- **THEN** 40 scenes are kept

### Requirement: Scene Budget Settings Stay In Range

`video_scene_max_frames`, the ceiling, SHALL default to 1,000 and take 40 to 20,000. `video_scene_frames_per_minute` SHALL default to 2 and take 0.5 to 15. A value outside its range SHALL read as its default. A keyframe cap above the ceiling SHALL raise the ceiling to the cap. The metrics pass SHALL keep up to the larger of 900 candidates and twice the ceiling.

#### Scenario: A ceiling above the range reads as the default

- **WHEN** an install sets the ceiling to 50,000
- **THEN** the ceiling in force is 1,000

#### Scenario: Frames per minute above the range read as the default

- **WHEN** an install sets 600 frames per minute
- **THEN** the frames per minute in force are 2

#### Scenario: A keyframe override above the ceiling keeps its budget

- **WHEN** an install sets `EVERMATTER_MAX_VIDEO_KEYFRAMES` to 1,500 and keeps the default ceiling
- **THEN** a 10-minute video's budget is 1,500

#### Scenario: The candidates do not hold a video below its ceiling

- **WHEN** a 240-minute video at the default ceiling holds a keyframe every 4 seconds
- **THEN** the metrics pass keeps up to 2,000 candidates, at least 7.2 seconds apart

### Requirement: Frames Commit In Bounded Batches

Outside an exact-v4 vault, the system SHALL commit a video's frames in batches of at most 40, each in its own hold of the vault boundary. A commit SHALL add a frame for each picture-vector time without one and SHALL NOT remove a stored frame of the video's current bytes. Before the first batch, it SHALL remove frames of earlier video bytes, at most 40 per hold. A re-detection SHALL trash each unmatched frame in its own hold. An exact-v4 vault SHALL commit a video's frames in one batch.

#### Scenario: A long video commits in several holds

- **WHEN** a file-mode vault commits 120 frames for one video
- **THEN** the frames commit in 3 batches, each in its own hold, and a foreground save can commit between two batches

#### Scenario: A failed later batch keeps the earlier frames

- **WHEN** a video's second batch fails to commit
- **THEN** the first batch's frames stay, and the video does not count as done

#### Scenario: A changed video clears in bounded holds

- **WHEN** a file-mode vault processes a video whose 120 stored frames name its earlier bytes
- **THEN** the worker removes them in 3 holds before the first new batch, and a foreground save can commit between two holds

#### Scenario: A save waits for one frame at most

- **WHEN** a foreground save arrives while the job moves unmatched frames to the trash
- **THEN** the save gets the vault boundary after the frame being moved, before the next one

### Requirement: Detection Settings Are Configuration

Each detection setting SHALL be read from its environment variable, then from the install's configuration file, then from its built-in default. The settings SHALL be the change threshold, the histogram threshold, the minimum scene length, the frames per minute, the ceiling, the tile grid, the tile threshold and the maximum gap. A changed setting SHALL apply to videos processed after the change and SHALL NOT re-process a stored video.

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

#### Scenario: A frame is written only where its read landed

- **WHEN** scene detection keeps a scene and the exact read of its frame time lands more than 1 ms away, or raises
- **THEN** that scene gets neither a picture vector nor a frame, and every frame written carries `frame_clock: file`

#### Scenario: A uniform sample names the frame it got

- **WHEN** the uniform sampler asks for a time between two keyframes
- **THEN** the keyframe names the earlier keyframe's time, whose picture it holds

#### Scenario: A video with one keyframe

- **WHEN** every uniform sample of a video decodes to the same frame
- **THEN** the video has one keyframe and one picture vector

### Requirement: Owner Re-Detection Of Stored Videos

`redetect-scenes` SHALL queue one job per named video; its reply SHALL first name each video queued. A job SHALL first remove frames of earlier video bytes. It SHALL keep each frame that holds a detected scene's time and picture, add the other detected scenes, and then trash each unmatched frame that no page links to, deeper-pass frames included. A job whose scenes and frames all match SHALL write nothing. It SHALL refuse on exact-v4, or when scene frames or picture search are off.

#### Scenario: A stored presentation gains its slides

- **WHEN** a video holds 40 stored frames that carry `frame_clock: file`, the install's ceiling is now 120, and the owner re-detects it
- **THEN** the stored frames at detected times keep their names and pages, the other detected times gain frames, and the unmatched frames move to the trash
- **AND** the job reports the frames kept, added and trashed

#### Scenario: A linked frame stays

- **WHEN** a page links to a stored frame whose time detection no longer keeps, and the owner re-detects the video
- **THEN** that frame and its page stay, and the job names it

#### Scenario: Re-detection removes a deeper pass's frame

- **WHEN** a deeper pass added an unlinked frame at a time that detection at the install's settings does not keep, and the owner re-detects the video
- **THEN** that frame and its page move to the trash, and the job counts it as trashed

#### Scenario: A lowered ceiling takes effect at re-detection

- **WHEN** a video holds 300 frames, the owner lowers the ceiling to 100, and re-detects the video
- **THEN** the video keeps at most 100 frames plus its linked frames, and the other frames move to the trash

#### Scenario: An unchanged video is left alone

- **WHEN** the owner re-detects a video whose stored frames carry `frame_clock: file` and whose detected frame times equal its stored frame times
- **THEN** the job reports `unchanged`, and no file, page or vector changes

#### Scenario: A frame whose picture is gone is replaced

- **WHEN** one stored frame's page remains and its JPEG is missing, and the owner re-detects the video at unchanged settings, with or without a media store
- **THEN** that time gains a new frame with its JPEG, the page without a JPEG moves to the trash, and the job does not report `unchanged`

#### Scenario: A trashed frame keeps one name

- **WHEN** re-detection moves an unmatched frame whose JPEG the media store does not hold to the trash
- **THEN** its JPEG and its page take one name there, with the page in the JPEG's companion slot
- **AND** a frame whose JPEG was evicted is fetched before the vault boundary is held, so a slow media store does not delay a foreground save

#### Scenario: A frame stored before the marker is replaced

- **WHEN** a video's stored frames lack `frame_clock: file`, and the owner re-detects it at unchanged settings
- **THEN** each detected scene gets a new frame under an index above the highest stored index, with its own text and vector
- **AND** only then each old frame and its page move to the trash, except a frame that a page links to, which the job names
- **AND** where a linked old frame and its new frame share a time, a video hit attaches the new frame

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

### Requirement: Every Re-Detection Request Reaches A Job

A `redetect-scenes` request SHALL reach a job that a worker claims. The operation SHALL return a failed or blocked row to pending unless `retry` leaves it, and its reply SHALL name the stages that run again. A settled job or a start SHALL return a waiting request's failed row to pending once per request and leave a blocked row alone. A job SHALL end only the request it read; a request while one is `queued` SHALL queue nothing. The operation SHALL refuse while the governance store is unreadable.

#### Scenario: A video whose job ended

- **WHEN** a video's job row is failed or blocked, and the owner re-detects the video
- **THEN** the row returns to pending with its picture stage, and the reply reports it pending
- **AND** when the row held a failed transcription, the reply says that the transcription runs again too

#### Scenario: A request made while the job runs

- **WHEN** the owner re-detects a video again while its re-detection job runs
- **THEN** the operation records nothing, queues nothing and replies with the running job's id

#### Scenario: A request made while a job with more stages runs

- **WHEN** the owner re-detects a video while a job of that video with a transcription stage runs, and that job completes or fails
- **THEN** the worker queues the video's picture stage again, and the re-detection finishes

#### Scenario: A start after the job failed

- **WHEN** a re-detection request waits, and the video's job row failed after the request merged into it
- **THEN** the next start returns that row to pending, and a worker claims its picture stage

#### Scenario: A start leaves a crashed job blocked

- **WHEN** a re-detection request waits on a job row that crashes in its media process until it is blocked, and the service starts again
- **THEN** the row stays blocked with its crash count, and `status` reports the request waiting with the row's next step

#### Scenario: An unreadable governance store refuses

- **WHEN** the owner re-detects a video while the vault's governance store cannot be read
- **THEN** the operation refuses with a reason that names the store, queues nothing, and the stored frames stay

### Requirement: A Re-Detection That Cannot Finish Says Why

A re-detection job that cannot finish for a reason other than a busy vault or changed video bytes SHALL end its request as `failed` with its reason, which `status` reports, and SHALL keep the verdict "needs re-detection". A new request or new video bytes SHALL clear the failure, and the startup scan SHALL NOT queue a failed request again. A video that leaves its path SHALL take its request with it.

#### Scenario: A failed commit removes nothing

- **WHEN** a batch of added frames fails to commit
- **THEN** every stored frame stays, and `status` reports the request `failed` with its reason instead of done

#### Scenario: A failed re-detection keeps the verdict

- **WHEN** a video has the verdict "needs re-detection", and its re-detection fails
- **THEN** `status` still reports the verdict with the failure

#### Scenario: A video that cannot be decoded ends its request

- **WHEN** the owner re-detects a video whose pictures cannot be read
- **THEN** `status` reports the request `failed` with its reason, and the startup scan does not queue it again
- **AND** a new request queues it again

#### Scenario: A frame that cannot move stays

- **WHEN** the vault refuses to move one unmatched frame to the trash
- **THEN** the job moves the other unmatched frames, and `status` reports the request `failed` with the frame that stayed

#### Scenario: A deleted video takes its request with it

- **WHEN** the owner deletes a video whose re-detection waits
- **THEN** `status` no longer counts the request

### Requirement: Status Says Whether A Job Will Run A Request

`status` SHALL derive a re-detection request's state when it reads it, and nothing SHALL write the queue only to make that state true. It SHALL report `queued` only while a worker will run the picture stage. Otherwise it SHALL report `waiting` with the job row's error and next step, as `status` names them for the job. The operation's reply, each batch row and the vault summary SHALL say the same.

#### Scenario: A request on a job that stopped waits

- **WHEN** a re-detection request's job row failed, crashed until blocked, ran over budget, is a stopped reprocess or is a batch write that needs reconciliation
- **THEN** `status` reports the request `waiting` with the row's error and next step, and the vault summary counts it waiting, not queued

#### Scenario: A request that a worker will run is queued

- **WHEN** the request's job row is pending or running with its picture stage, is pending with other stages before the worker queues it once more, or waits for memory
- **THEN** `status` reports the request `queued`

#### Scenario: A request without a job row waits

- **WHEN** no job row of the video carries a waiting request
- **THEN** `status` reports it `waiting`, and its next step is to ask for re-detection again

#### Scenario: The reply says that the request waits

- **WHEN** the owner re-detects a video whose job row `retry` leaves, for one path or in a batch
- **THEN** the reply's first sentence says that the re-detection waits, with the row's error and the step that clears it, and the request stays stored
- **AND** a batch reply counts as queued only the videos that a job will run, and each waiting row has the outcome `waiting`

#### Scenario: A job that keeps failing waits

- **WHEN** a waiting request's job fails again after its one return to pending
- **THEN** the row stays failed, `status` reports the request `waiting` with that error, and the job does not run a third time

### Requirement: A Change Inside Part Of The Picture Starts A Scene

Detection SHALL split each candidate's grayscale picture into tiles. A tile's step SHALL be its mean absolute difference from the same tile in the previous candidate. A tile SHALL cut a boundary when its step exceeds the tile threshold and each of its preceding N steps stayed below half that threshold. The rule SHALL NOT read the scene's anchor. A boundary's score SHALL be the larger of its whole-frame score and its tile score. A grid of one tile a side SHALL turn the tile rule off.

#### Scenario: A change inside a small box starts a scene

- **WHEN** a video shows content in a small box beside a camera inset, and the box changes three times while the rest of the picture stays still
- **THEN** detection cuts a boundary at each change, and each new scene gets a frame

#### Scenario: Steady motion in one region cuts nothing

- **WHEN** a camera inset moves throughout a stretch, each step changing its tiles by a similar amount, and nothing else changes
- **THEN** detection cuts no boundary in that stretch, wherever the scene's anchor lies

#### Scenario: A still tile that changes after motion elsewhere cuts

- **WHEN** a camera inset moves for a minute, and then a box tile that held still for its last N steps changes abruptly
- **THEN** detection cuts a boundary at that change

#### Scenario: A tile without enough history does not cut

- **WHEN** a tile changes abruptly at the video's second candidate, with N set to 3
- **THEN** the tile rule cuts no boundary there, and the whole-frame rule still applies

#### Scenario: A tile change scores like a whole-frame change

- **WHEN** a tile's step equals the tile threshold
- **THEN** its boundary scores as a whole-frame change at the whole-frame threshold does, so the budget merge weighs the two alike

#### Scenario: A grid of one keeps today's detection

- **WHEN** the tile grid is set to 1
- **THEN** detection cuts the same boundaries as the whole-frame rule alone

### Requirement: Tile Rule Settings Stay In Range

`video_scene_tile_grid` SHALL default to 4 and take 1 to 8. `video_scene_tile_threshold` SHALL default to 0.08 and take 0.01 to 1. `video_scene_tile_still_steps`, the step count N, SHALL default to 3 and take 1 to 8. A value outside its range SHALL read as its default.

#### Scenario: A grid above the range reads as the default

- **WHEN** an install sets the tile grid to 32
- **THEN** the grid in force is 4

### Requirement: No Long Stretch Without A Frame

After the budget merge, detection SHALL add scenes wherever a stretch without a frame, start and end included, exceeds the gap in force. It SHALL take them from the metrics pass's candidates nearest to evenly spaced times. The gap in force SHALL be the larger of the maximum gap and the video's length divided by 60, so a video gets at most 60 gap scenes. They SHALL be ordinary scenes, SHALL NOT spend the scene budget, and SHALL fit within the ceiling. A gap of 0 SHALL turn the rule off.

#### Scenario: A static stretch gains frames

- **WHEN** a video holds one picture from 2:00 to 5:00, the maximum gap is 60 seconds, and candidates exist throughout
- **THEN** the stretch gains frames, and no two consecutive kept frames lie more than 60 seconds apart

#### Scenario: A long static video gets at most 60 gap frames

- **WHEN** a 180-minute video detects one scene, the maximum gap is 60 seconds, and candidates exist throughout
- **THEN** the gap in force is 180 seconds, and the video gains at most 60 gap frames

#### Scenario: The gap does not spend the budget

- **WHEN** detection keeps as many scenes as the scene budget, the ceiling has room, and stretches longer than the gap remain
- **THEN** the gap scenes are added beyond the budget

#### Scenario: The ceiling bounds the gap

- **WHEN** detection keeps as many scenes as the ceiling
- **THEN** detection adds no gap scene

#### Scenario: An added scene is an ordinary scene

- **WHEN** detection adds a scene for the gap
- **THEN** that scene gets a vector, a frame page and the frame-clock marker, as a detected scene does

#### Scenario: A stretch without a candidate stays

- **WHEN** a stretch longer than the gap holds no candidate keyframe
- **THEN** detection adds no scene inside it

#### Scenario: A gap of zero adds nothing

- **WHEN** the maximum gap is 0
- **THEN** detection adds no scene beyond those it detected

#### Scenario: Exact-v4 capacity bounds the gap

- **WHEN** an exact-v4 vault's video keeps as many scenes as the catalog's capacity
- **THEN** detection adds no gap scene

### Requirement: An Agent Can Ask For A Deeper Pass

`redetect-scenes` SHALL take optional `start_sec`, `end_sec` and `max_gap_secs` for one video. A request that sets any of them SHALL run a deeper pass from `start_sec` to `end_sec`, and SHALL be refused without both. The pass SHALL read every keyframe in the range, keep every boundary that detection allows, and add gap frames so that no stretch exceeds `max_gap_secs`. It SHALL add frames only at times without one, trash none, and stay within the ceiling.

#### Scenario: A user asks to look closer at part of a video

- **WHEN** an agent asks for a deeper pass over 40:00 to 42:30 of a stored video with `max_gap_secs` 10
- **THEN** the job adds frames at the range's detected changes and at gaps of at most 10 seconds
- **AND** every frame stored before the pass stays

#### Scenario: The ceiling binds a deeper pass

- **WHEN** a deeper pass would add 300 frames to a video whose ceiling leaves room for 100
- **THEN** the pass adds the 100 strongest boundaries first, then gap frames, and reports the frames it left out

#### Scenario: A deeper pass needs its range

- **WHEN** a request sets `max_gap_secs` 10 and `start_sec` 600 without `end_sec`
- **THEN** the operation refuses and says to name both `start_sec` and `end_sec`

#### Scenario: A deeper pass names one video

- **WHEN** a request sets `start_sec` and names two videos in `paths`
- **THEN** the operation refuses and says to name one video in `path`

#### Scenario: A range whose start is not before its end

- **WHEN** a request sets `start_sec` 600 and `end_sec` 300
- **THEN** the operation refuses and names both values

#### Scenario: A gap below the minimum scene length

- **WHEN** a request sets `max_gap_secs` 1
- **THEN** the operation refuses and names the smallest gap it accepts

#### Scenario: A deeper pass on an exact-v4 vault

- **WHEN** an agent asks for a deeper pass on an exact-v4 vault
- **THEN** the operation refuses with the reason, as re-detection does

### Requirement: A Deeper Pass States Its Cost Before It Runs

The deeper pass's reply SHALL return the job's id at once and lead with the video, the range and when the job is expected to run. It SHALL state the frames already stored in the range and in the video, the longest stretch in the range without a frame, the most frames the pass can add, their estimated bytes, the work per frame, and the wait before the job runs, or `unknown`. `status` SHALL report the frames the pass added, the frames the ceiling left out and the time it took.

#### Scenario: The reply states the cost

- **WHEN** an agent asks for a deeper pass over a 150-second range of a video whose stored frames average 40 KB
- **THEN** the reply states the most frames the pass can add, their bytes from that average plus the picture and text rows, and one decode, one picture encode and one OCR run per frame

#### Scenario: An install without job history

- **WHEN** the install has run no picture-search job yet
- **THEN** the reply states the wait as `unknown`, not as zero

#### Scenario: Status reports the result

- **WHEN** a deeper pass finished
- **THEN** `status` for the video reports the frames added, the frames left out and the time taken

### Requirement: An Agent Follows A Deeper Pass As A Job

A deeper pass SHALL run as a media job that the agent does not wait on. While it runs, `status` for the video SHALL report its step, the frames encoded and the frames committed so far against the reply's bound, and the time so far. Outside a store-mode media child, the pass SHALL store each batch's picture rows and commit its frames before it decodes the next batch.

#### Scenario: The agent polls a running pass

- **WHEN** a deeper pass has committed its first batch of 40 frames and is still running
- **THEN** `status` for the video reports the step, the frames encoded, 40 frames committed against the reply's bound, and the time so far
- **AND** `list_directory` on the video's frames folder lists the 40 frames, and `get` reads each one

#### Scenario: A pass stops between a batch's rows and its frames

- **WHEN** a deeper pass stored one batch's picture rows and stopped before it committed that batch's frames
- **THEN** the next run adds a frame at each of those times, and no picture time stays without a frame

#### Scenario: A store-mode media child runs the pass

- **WHEN** the vault is in store mode and a media child runs a deeper pass
- **THEN** the reply says the frames appear when the job ends
- **AND** `status` reports the frames encoded while the job runs, and 0 frames committed until it ends

### Requirement: An Agent Can Ask For More Of The Same Video

A later pass on the same video SHALL add frames only at times without a stored frame. A request that the stored frames already meet SHALL queue nothing and say so. While any request for the video, plain or deeper, is queued or running, a new request of either kind SHALL queue nothing and reply with that job's id. The video's request row SHALL hold the pass's range and gap.

#### Scenario: The user asks for more later

- **WHEN** a deeper pass at `max_gap_secs` 10 finished over 600 to 900 seconds, and the agent asks for a pass at `max_gap_secs` 4 over 700 to 1,000 seconds
- **THEN** the new job adds frames only at times without a stored frame, and encodes, OCRs and indexes only those frames

#### Scenario: The stored frames already meet the request

- **WHEN** an agent repeats a finished pass with the same range and gap
- **THEN** the operation queues nothing and its reply says the range is already indexed at that gap

#### Scenario: A pass on the video is already running

- **WHEN** an agent asks for a deeper pass while another pass on the same video is running
- **THEN** the operation queues nothing and replies with the running job's id and range

#### Scenario: A plain re-detection while a pass is queued

- **WHEN** the owner asks for a plain re-detection while a deeper pass on the same video is queued
- **THEN** the operation queues nothing and replies with the pass's job id and range, and the pass runs with its own range and gap

### Requirement: A Frame Without Text Gets No Text Embedding

The semantic index SHALL skip a scene-frame page whose extracted text is exactly `extract.NO_TEXT_DETECTED`. Every other scene-frame page SHALL keep its text embedding.

#### Scenario: A frame with no text

- **WHEN** OCR finds no text on a scene frame
- **THEN** its page gets no text embedding, and the frame stays findable by picture and by the lexical lanes

#### Scenario: A frame with text

- **WHEN** OCR finds a line of text on a scene frame
- **THEN** its page gets a text embedding as before

#### Scenario: An old tagged frame without OCR text

- **WHEN** a scene frame that the retired image tagger touched has no OCR text, so its extracted text is only its `Tags: ...` line
- **THEN** its page keeps its text embedding, and its tag words give no vote in a search restricted to pictures while the picture lane runs

### Requirement: A Page Of Video Hits Finds Its Frames In One Read

`find` SHALL resolve the shown frames of one result page's video hits through one read of the lexical catalogue, by parent video and frame time. It SHALL list a video's frames folder only when the catalogue has no complete answer. Where two frames share a time, the frame with the higher index SHALL win.

#### Scenario: A page of video hits lists no folder

- **WHEN** a search returns ten video hits, each with a picture match, and the catalogue is complete
- **THEN** one catalogue read resolves their frames, and no frames folder is listed

#### Scenario: An incomplete catalogue falls back

- **WHEN** the catalogue has no complete answer for a search
- **THEN** each video hit's frame comes from its frames folder, as before this change

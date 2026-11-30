## ADDED Requirements

### Requirement: A Windowed Video Read Returns The Spoken Lines

Outside a Cloud cell, a windowed `read_media` video read SHALL return the timed transcript lines of the video's page that fall in the window. It SHALL return at most 2,000 characters and SHALL mark a cut. It SHALL return lines only when the reader's release of that page is full, without the spans that release withholds. It SHALL state when the page has no timed transcript. It SHALL write nothing to the vault.

#### Scenario: An agent sees the slide and reads what was said

- **WHEN** a reader with full release of a video's page reads the video from 12:15 to 12:45
- **AND** the page's transcript holds lines at 12:20 and 12:40
- **THEN** the answer holds the window's frames and both lines, each with its time

#### Scenario: A reader below full release gets frames only

- **WHEN** a reader may view a video's frames but the release of the video's page is below full
- **THEN** the answer holds the frames, no spoken line and no reason

#### Scenario: A transcript without times names its state

- **WHEN** a reader with full release reads a window of a video whose transcript has no timed lines
- **THEN** the answer holds the frames and states that the transcript is untimed

#### Scenario: A long window is cut

- **WHEN** the lines in the window exceed 2,000 characters
- **THEN** the answer holds the first lines within that bound and marks the cut

#### Scenario: A read without a window is unchanged

- **WHEN** a reader reads a video without `start_sec` and `end_sec`
- **THEN** the answer holds no spoken lines and is otherwise as before

#### Scenario: A Cloud cell's read is unchanged

- **WHEN** a Cloud cell serves a windowed video read
- **THEN** the answer holds frames and no spoken lines

### Requirement: A Video Hit Opens At Its Moment

When a video hit carries a matched time, its next action's `read_media` call SHALL hold a window of 15 seconds each side of that time. The window SHALL start no earlier than 0, and the call SHALL ask for at most 4 frames. The matched time SHALL be `scene_match_at`, else `clip_match_at`, else `transcript_match_at`. A hit without a matched time SHALL keep the call without a window.

#### Scenario: An agent sees the matched slide

- **WHEN** a search returns a video hit with `scene_match_at` 12:30
- **THEN** the next action calls `read_media` for that video with `start_sec` 735, `end_sec` 765 and `max_frames` 4

#### Scenario: A match in the first seconds starts at zero

- **WHEN** a video hit carries `clip_match_at` 0:05 and no `scene_match_at`
- **THEN** the next action's window runs from `start_sec` 0 to `end_sec` 20

#### Scenario: A hit without a matched time keeps the plain call

- **WHEN** a video hit carries no matched time
- **THEN** the next action calls `read_media` for that video without a window

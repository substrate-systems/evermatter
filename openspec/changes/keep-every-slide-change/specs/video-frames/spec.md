## ADDED Requirements

### Requirement: A Windowed Video Read Returns The Spoken Lines

Outside a Cloud cell, a windowed `read_media` video read SHALL return the timed transcript lines of the video's page that fall in the window, up to 2,000 characters, and SHALL mark a cut. It SHALL return lines only when the reader's release of that page is full, without the spans that release withholds. To such a reader it SHALL state why no line is returned: an untimed transcript, unfinished processing, a missing part that the window needs, or no transcript. It SHALL write nothing to the vault.

#### Scenario: An agent sees the slide and reads what was said

- **WHEN** a reader with full release of a video's page reads the video from 12:15 to 12:45
- **AND** the page's transcript holds lines at 12:20 and 12:40
- **THEN** the answer holds the window's frames and both lines, each with its time

#### Scenario: A reader below full release gets frames only

- **WHEN** a reader may view a video's frames but the release of the video's page is below full
- **THEN** the answer holds the frames, no spoken line and no state, whether or not the page holds a transcript

#### Scenario: A transcript without times names its state

- **WHEN** a reader with full release reads a window of a video whose transcript has no timed lines
- **THEN** the answer holds the frames and states that the transcript is untimed

#### Scenario: Unfinished processing is not reported as silence

- **WHEN** a reader with full release reads a window of a video whose processing is still pending
- **THEN** the answer holds the frames and states that processing is pending, not that the video has no transcript

#### Scenario: A long window is cut

- **WHEN** the lines in the window exceed 2,000 characters
- **THEN** the answer holds the first lines within that bound and marks the cut

#### Scenario: A read without a window is unchanged

- **WHEN** a reader reads a video without `start_sec` and `end_sec`
- **THEN** the answer holds no spoken lines and is otherwise as before

#### Scenario: A Cloud cell's read is unchanged

- **WHEN** a Cloud cell serves a windowed video read
- **THEN** the answer holds frames and no spoken lines

### Requirement: Spoken Lines Say What They Cannot Show

The lines of a windowed read SHALL include the last line that starts before the window, marked as earlier. They SHALL NOT include the text that stands for a recording without speech. When the read could open the video and its sound starts half a second or more after the file, the answer SHALL state the gap between the lines' times and the frames' times.

#### Scenario: A line began before the window

- **WHEN** the transcript holds lines at 1:00 and 12:00 and the window runs from 5:00 to 5:30
- **THEN** the answer holds the line of 1:00 with its time and a mark that it began before the window

#### Scenario: A silent recording gives no words

- **WHEN** a reader with full release reads a window of a video in which nobody speaks
- **THEN** the answer holds the frames and an empty list of lines

#### Scenario: A part of the transcript is missing

- **WHEN** the window starts before a missing part of the transcript and reaches into it
- **THEN** the answer holds the lines before the missing part and states that the rest is unreadable

### Requirement: Words Do Not Depend On A Picture

Outside a Cloud cell, when the pictures of a window cannot be read but its spoken lines can, the answer SHALL hold the lines and say what failed. A call with a wrong argument or path and a read that ran out of time SHALL fail whole. Any other failure without lines SHALL state why no line is returned. When the window holds no picture for its first sample, the answer SHALL say when its pictures start and name the read that shows its start.

#### Scenario: A slide is held for the whole window

- **WHEN** no frame of the video starts inside the window and the transcript holds lines there
- **THEN** the answer holds those lines and no frame, and names the read that shows what was on screen at the window's start

#### Scenario: A new slide appears inside the window

- **WHEN** a slide has been on screen since before the window and the next one appears near its end
- **THEN** the answer holds the next slide with its time, says that its pictures start there, and names the read that shows the window's start

#### Scenario: The original of a video cannot be reached

- **WHEN** the store that holds a video's original is away and the video's page holds lines in the window
- **THEN** the answer holds those lines and says that the original could not be read

### Requirement: A Video Hit Opens At Its Moment

When a video hit carries a matched time, its next action's `read_media` call SHALL hold a window of 15 seconds each side of that time, starting no earlier than 0, and SHALL ask for at most 4 frames. The matched time SHALL be `transcript_match_at`, else `clip_match_at`, else `scene_match_at`. A hit without a matched time SHALL keep the call without a window. The move's text SHALL tell the agent to window another video hit the same way.

#### Scenario: An agent hears the matched words

- **WHEN** a search returns a video hit with `transcript_match_at` 12:30 and `scene_match_at` 13:10, the nearest stored frame
- **THEN** the next action calls `read_media` for that video with `start_sec` 735, `end_sec` 765 and `max_frames` 4

#### Scenario: A frame match opens at its frame

- **WHEN** a video hit carries `scene_match_at` 12:30 and no other matched time
- **THEN** the next action's window runs from `start_sec` 735 to `end_sec` 765

#### Scenario: A match in the first seconds starts at zero

- **WHEN** a video hit carries `clip_match_at` 0:05 and no `transcript_match_at`
- **THEN** the next action's window runs from `start_sec` 0 to `end_sec` 20

#### Scenario: A hit without a matched time keeps the plain call

- **WHEN** a video hit carries no matched time
- **THEN** the next action calls `read_media` for that video without a window

## MODIFIED Requirements

### Requirement: Windowed Sampling

The tool SHALL accept optional `start_sec` and `end_sec` to confine sampling to a window. Returned timestamps SHALL fall inside the clamped window. An invalid window (`start_sec < 0`, `end_sec ≤ start_sec`, or `start_sec` at or past the video's end) SHALL fail with `BAD_RANGE`. When the duration is unknown, a call without a window SHALL sample the first frames in order, and a windowed call SHALL return no frame and name the `at_sec` read.

#### Scenario: Drill-down around a search hit

- **WHEN** a client re-calls the tool with `start_sec`/`end_sec` bracketing a timestamp
  surfaced by `search_memory` (`scene_match_at` or `clip_match_at`)
- **THEN** all returned frames' timestamps lie within that window

#### Scenario: Window past the end of the video

- **WHEN** `start_sec` is at or beyond the video's duration
- **THEN** the call fails with `BAD_RANGE` naming the video's duration

#### Scenario: A window on a video of unknown length

- **WHEN** a client reads a window of a video whose duration is unknown
- **THEN** no frame comes back, and the message names a read with `at_sec`

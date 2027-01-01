## ADDED Requirements

### Requirement: A Windowed Video Read Returns The Spoken Lines

Outside a Cloud cell, a windowed `read_media` video read SHALL return the timed transcript lines of the video's page that start in the window, and the last line that starts before it, marked as earlier. The lines SHALL take at most the characters of one window of the page's own reader. A cut SHALL be marked, and say how to read on. It SHALL return lines only when the reader's release of that page is full, without the spans that release withholds. The read SHALL write nothing to the vault.

#### Scenario: An agent sees the slide and reads what was said

- **WHEN** a reader with full release of a video's page reads the video from 12:15 to 12:45
- **AND** the page's transcript holds lines at 12:20 and 12:40
- **THEN** the answer holds the window's frames and both lines, each with its time

#### Scenario: A slide is held for the whole window

- **WHEN** no frame of the video starts inside the window and the transcript holds lines there
- **THEN** the answer holds those lines and no frame, and names the read that shows the picture on screen

#### Scenario: A reader below full release gets frames only

- **WHEN** a reader may view a video's frames but the release of the video's page is below full
- **THEN** the answer holds the frames, the fixed statement and no spoken line, whether or not the page holds a transcript

#### Scenario: A long window is cut

- **WHEN** the lines in the window exceed that bound
- **THEN** the answer holds the first lines within it, marks the cut, and gives the time of the first line that is left out

#### Scenario: One line is longer than a read

- **WHEN** the window's first line alone exceeds that bound
- **THEN** the answer holds the start of that line, marks the cut, and gives the page read that goes on from that line

#### Scenario: A read without a window is unchanged

- **WHEN** a reader reads a video without `start_sec` and `end_sec`
- **THEN** the answer holds no spoken lines and is otherwise as before

#### Scenario: A Cloud cell's read is unchanged

- **WHEN** a Cloud cell serves a windowed video read
- **THEN** the answer holds frames and no spoken lines

### Requirement: Spoken Lines Name Their Limits

Outside a Cloud cell, every answer to a windowed read SHALL state, in one text that is the same for every reader and video, that the lines carry the transcript's own times and that no line does not mean that nobody speaks. An earlier line above 500 characters SHALL come without its text and with the page read that holds it. The read SHALL show the times that the page stores and SHALL NOT convert them.

#### Scenario: No line is not reported as silence

- **WHEN** a window holds frames and the video's transcript is absent, pending, untimed or without a line there
- **THEN** the answer holds the frames and no spoken line, and states that people may still speak there

#### Scenario: One long turn covers the window

- **WHEN** a transcript gives one time for a speaker turn of several minutes and the window lies inside that turn
- **THEN** the answer names the turn's start and the read that opens its text, and quotes none of it

#### Scenario: Supplied subtitles keep their times

- **WHEN** a video whose sound starts 4 seconds after its first picture has supplied subtitles with a cue at 1:00
- **THEN** the answer shows that cue at 1:00, as the page does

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

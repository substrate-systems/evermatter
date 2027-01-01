## RENAMED Requirements

- FROM: `### Requirement: Default-Off and Byte-Identical When Unset`
- TO: `### Requirement: On at Home, Off in a Cell Unless Set`

## MODIFIED Requirements

### Requirement: On at Home, Off in a Cell Unless Set

Scene detection and frame persistence SHALL run on a personal server unless `EVERMATTER_VIDEO_SCENE_FRAMES`, or the config key `video_scene_frames`, turns them off. A Cloud or hosted cell SHALL run them only when the setting is on. The environment SHALL win over the config file, and an empty variable SHALL count as not set. When they are off, video CLIP indexing SHALL be the uniform sampling, no files SHALL be written, and `find` output SHALL be unchanged.

#### Scenario: Flag unset leaves the video path unchanged

- **WHEN** a Cloud cell processes a video with `EVERMATTER_VIDEO_SCENE_FRAMES` unset
- **THEN** keyframe selection, ClipIndex rows, and find results are those of the uniform sampler, and no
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

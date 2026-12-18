## MODIFIED Requirements

### Requirement: The resolver runs apart from the service

The service SHALL run each `media-text` read in a short-lived child process. The child SHALL receive only the canonical address, the row's extractor name, the step and its limits. A recording step SHALL also receive the row's recording values, the chosen formats and the path of the script runtime. The child SHALL run no other extractor, plugin or configuration, and it SHALL use no cookies. Its environment SHALL hold no Evermatter setting or secret.

#### Scenario: A link that tries to steer the resolver
- **WHEN** a link carries an option or a second address beside a valid video id
- **THEN** the child receives only the canonical address made from the id

#### Scenario: A link that asks for a higher quality
- **WHEN** a link to a video carries a quality option, and the call asks for `video` without a height
- **THEN** the child receives the canonical address and the row's default height, and nothing from the link's options

## ADDED Requirements

### Requirement: A saved video offers its sound, its picture and its speakers

A `media-text` row MAY offer the parts `sound`, `video` and `speakers`. The row SHALL then give the default and the largest height, and the largest size of a recording. `video` SHALL take `max_height`. Without one, the service SHALL take the row's default height. A save without `parts` SHALL fetch none of the three.

#### Scenario: Nobody asked for the video
- **WHEN** a video link is saved without `parts`
- **THEN** `sound`, `video` and `speakers` read `not_fetched`, and each names the call that fetches it

#### Scenario: The first save asks for the video
- **WHEN** a person saves a new video link with `parts: ["video"]`
- **THEN** the reply is `saved_text_only` with `captions` as `present` and `video` as `pending`
- **AND** the service starts no comments job

### Requirement: A recording is offered only where a Source can be removed

The service SHALL start the fetch of a sound or a video only in the `personal` deployment column, for a row that is `on` there. The install SHALL also offer the removal of a saved Source. Elsewhere the service SHALL download nothing, and SHALL report the part as `not_fetched` with the reason. Speaker labels on a recording that is already kept SHALL NOT need this.

#### Scenario: A hosted cell
- **WHEN** a hosted cell receives a video link with `parts: ["video"]`
- **THEN** it starts no resolver, downloads nothing and reports `saved_link_only`
- **AND** `video` reads `not_fetched` with the row's reason

#### Scenario: An install that cannot remove a Source
- **WHEN** a personal server that does not offer the removal of a Source receives a video link with `parts: ["sound"]`
- **THEN** it saves the captions as before
- **AND** `sound` reads `not_fetched` and says that this install keeps no recording until it can remove one

### Requirement: The recording fetch takes only what the site gives to anyone

A recording step SHALL read only the one item that the person named. It SHALL NOT use a login, a cookie, an attestation token or paid access, and it SHALL NOT answer a bot check. When the site gives no format without one of these, the service SHALL keep no file and SHALL say so in the part.

#### Scenario: The site asks for a sign-in
- **WHEN** the site gives the formats of a video only after a sign-in
- **THEN** the service sends no credentials and keeps no file
- **AND** the part reads `failed` with the neutral reason and the step to ask again later
- **AND** the captions and the comments that were saved stay `present`

#### Scenario: A live video
- **WHEN** the resolver's data says that the video is live
- **THEN** the part reads `unavailable` and says to ask again after the video has ended
- **AND** a request after that end opens a new job

### Requirement: The script runtime runs only in a recording step

The child SHALL start the script runtime only in a recording step of a row that asks for it. The runtime SHALL run without file access and without network access. The solver scripts SHALL come only from the installed package, and the child SHALL download no code. The service SHALL end the runtime with the child, and the child SHALL end with the service.

#### Scenario: A text step
- **WHEN** the service reads the captions or the comments of a video
- **THEN** the child starts no script runtime

#### Scenario: A recording step that hangs
- **WHEN** a recording step does not finish in its time limit
- **THEN** the service ends the child, the script runtime and every process that they started

#### Scenario: The service process is killed
- **WHEN** the service process is killed during a recording step and starts again
- **THEN** the old child and its script runtime have ended, and one child works on the recording

#### Scenario: The solver scripts do not match the resolver
- **WHEN** the installed resolver does not accept the installed solver scripts
- **THEN** no recording step starts
- **AND** the part reads `not_fetched` and names the extra to upgrade

### Requirement: The service checks free disk before it downloads

The service SHALL admit a recording against free disk before it writes a byte of it. The admission SHALL cover everything that the job writes at its peak, from the size that the site states. A refusal SHALL name the free space, the floor and the size needed. The child SHALL stop at the admitted size.

#### Scenario: Too little free disk
- **WHEN** the site states a size that does not fit above the free-space floor
- **THEN** the service downloads nothing
- **AND** the part reads `failed` with the free space, the floor, the size needed and the steps that can help
- **AND** the sentence says that the words are saved and that the recording did not fit on the disk

#### Scenario: The site states no size
- **WHEN** the site states no size and gives no bitrate for the chosen formats
- **THEN** the service asks for room for the row's largest size before it downloads

#### Scenario: The site gives more than it stated
- **WHEN** the download reaches the admitted size and the site still sends bytes
- **THEN** the child stops, the service keeps no file, and the part reads `failed` with that reason

#### Scenario: A video larger than the row allows
- **WHEN** the site states a size above the row's largest size
- **THEN** the job ends before the download
- **AND** the part states both sizes and offers a smaller height or the sound alone

### Requirement: A recording is the original of its own Source

The service SHALL file the sound or the video as the original of a Source of its own, as it files an uploaded recording. It SHALL NOT replace or overwrite the original of any Source. The existing media reads SHALL work on it without change.

#### Scenario: A frame at a named time
- **WHEN** the `video` of a saved link is `present`, and an agent passes its path to `read_media` with `at_sec: 250`
- **THEN** the read returns the frame at 4:10 of the video

#### Scenario: The sound alone
- **WHEN** a call asks for `sound`, and the agent passes the path of the `present` part to `read_media` as audio
- **THEN** the read returns the levels, the bands and the spectrogram of the range, and states that the codec is lossy
- **AND** the service downloaded no picture

### Requirement: A recording is kept with its video

The service SHALL file each recording as a kept page of its video. It SHALL do so also when another Source already keeps a file with the same bytes. A search SHALL keep a frame as a result of its recording.

#### Scenario: The service stops just after the filing
- **WHEN** the service stops after the recording is filed and before the job ends
- **THEN** the recording's page already names the video's Source, and the next start files no second Source

#### Scenario: A search for a speaker
- **WHEN** the captions page of a video states no speakers, its recording names one, and a search filters by that speaker
- **THEN** the hit is the recording, and it names the video's Source

#### Scenario: A search for video files
- **WHEN** a search filters by a video file type, and a saved video has captions and a whole video
- **THEN** the hit is the recording and not the captions page

#### Scenario: The words and a frame both match
- **WHEN** a search matches the captions of a video and a frame of its recording
- **THEN** the result is one hit, and it names the recording with the matched frame and its time

#### Scenario: The answer to the filing was lost
- **WHEN** a recording was filed, its job ended as `failed` because no answer came, and the person asks again
- **THEN** the part reads `present`, and the service downloads nothing

#### Scenario: The same bytes are kept elsewhere
- **WHEN** another Source already keeps a file with the same bytes as the recording
- **THEN** the recording gets its own Source that names the video's Source

#### Scenario: Captions appear after the recording
- **WHEN** a video without captions has a recording, the site now gives captions, and the person saves the link again
- **THEN** the service reads the captions and files them as the video's text
- **AND** the recording's page names that Source, and the service downloads no file

### Requirement: A recording is stored as the site gave it

The service SHALL copy the streams that the site gives into one file without re-encoding them. It SHALL keep a file only when the file opens, holds the sound and, for `video`, the picture, and lasts as long as the site states. When no container of the media reads holds the streams, or the check fails, it SHALL keep no file and SHALL report `failed`.

#### Scenario: Two streams
- **WHEN** the site gives the video and the audio as two streams
- **THEN** the recording is one file that holds both, and the frame read and the audio read work on it

#### Scenario: A download that was not whole
- **WHEN** the file is shorter than the duration that the site states
- **THEN** the service keeps no file, and the part reads `failed` with the step to ask again

### Requirement: A recording carries the original sound when the site marks it

When the site gives several audio tracks, the service SHALL take the track marked as the original recording. Without that mark it SHALL take the site's default track, and without both the best track. The recording's page SHALL state which of the three it is, and the language of the track or that the site states none.

#### Scenario: A video with dubs
- **WHEN** the site marks one track as the original and gives tracks in other languages
- **THEN** the recording holds the original track, and its page names that track's language

#### Scenario: No track is marked as the original
- **WHEN** the site marks only a default track
- **THEN** the recording holds that track
- **AND** its page says that it is the site's default track and can be a dub

### Requirement: The recording's Source states where its file came from

The recording's Source SHALL state the canonical address, the date of the download, and the resolver with its version. It SHALL state the codecs, the height of a video and whether the service joined two streams. It SHALL say that the file is the site's encoding. It SHALL take the protection of the video's Source.

#### Scenario: A video that is not public
- **WHEN** the video's Source is raw-protected because the video is unlisted
- **THEN** the recording's Source is raw-protected too

### Requirement: A video's spoken words are kept once

When another page of the video holds the spoken words, a recording SHALL be filed without text, and its page SHALL say where the words are. Captions SHALL count as the spoken words only when their header says that they are in the video's language. The service SHALL NOT start speech recognition on such a recording unless a call asks for that. When no page holds the spoken words, the service SHALL transcribe the recording as an uploaded one.

#### Scenario: A video with captions
- **WHEN** a recording is filed for a video with captions in its own language, on a server that labels every recording by default
- **THEN** its page names the video's Source as the place of the words, and no speech recognition runs

#### Scenario: A video without captions
- **WHEN** a recording is filed for a video whose Source holds only its details
- **THEN** the service transcribes the recording, and the recording's Source holds the spoken words

#### Scenario: Only a translation is kept
- **WHEN** a recording is filed for a video in English whose only captions are in Spanish
- **THEN** the service transcribes the recording, and the captions stay

#### Scenario: The video after the transcribed sound
- **WHEN** the kept sound of a video without captions was transcribed, and the whole video is filed later
- **THEN** no second transcription runs, and the video's page says that the words are with the sound

### Requirement: A further recording joins the kept one

A request that a kept recording answers SHALL download nothing. Any other request SHALL file one more recording beside it and SHALL replace none. A kept video with sound SHALL answer `sound`. A kept video SHALL answer a call that names no height, and each height up to its own. When the site gives no greater height than the kept one, the service SHALL download nothing and SHALL say so.

#### Scenario: The sound first, then the video
- **WHEN** the sound of a video is kept and a call asks for `video`
- **THEN** the service files the whole video beside the sound, and both name the video's Source
- **AND** the labels and the names on the sound's page stay

#### Scenario: The video first, then the sound
- **WHEN** a whole video with sound is kept and a call asks for `sound`
- **THEN** `sound` reads `present` with the video's path, and the service downloads nothing

#### Scenario: A greater height
- **WHEN** a video is kept at 720 pixels, the site gives 1080, and a call asks for 1080
- **THEN** `video` stays `present` while the larger one is fetched, and then gives the larger one and lists the smaller one

### Requirement: Speaker labels come from the kept sound

For `speakers`, the service SHALL ask the media worker to label a kept recording. When none is kept, it SHALL fetch the sound and file it with labels asked, in one transcription. Before any fetch it SHALL check that labels are set up on the server. The labelled words SHALL be on the recording's page, and the captions SHALL stay as they are. When labels do not come, `speakers` SHALL read `failed`, and the service SHALL NOT present the words as labelled.

#### Scenario: No sound is kept
- **WHEN** a video is saved with its captions, and a call names `speakers`
- **THEN** the service fetches the sound, and then `speakers` reads `present` with the page of the labelled words
- **AND** the page of the captions is unchanged

#### Scenario: The sound is already kept
- **WHEN** a recording of the video is kept, and a call names `speakers`
- **THEN** the service calls the site for nothing and labels that recording
- **AND** when the labels are ready, the sentence gives the number of voices and how many have a name

#### Scenario: Labels are not set up
- **WHEN** the server has no speaker labels set up, and a call names `speakers`
- **THEN** the service downloads nothing, and `speakers` reads `not_fetched` with the setup step

#### Scenario: Sound without speech
- **WHEN** the kept sound holds no speech
- **THEN** `speakers` reads `unavailable` and says so

### Requirement: A voice without a profile stays anonymous

A label SHALL carry a name only from an enrolled profile or from a person who named it. Every other voice SHALL keep a neutral label. The service SHALL NOT take a name from the title, the description, the captions or the words. The sentence and the part SHALL give the number of voices and how many have a name. When none has one, the sentence SHALL say that the person can name them.

#### Scenario: The title names the guest
- **WHEN** the title of a video names two people, and neither voice has a profile
- **THEN** the labels read `Speaker A` and `Speaker B`
- **AND** the sentence is "The recording now shows two voices without names. Say who they are, and the names are added."

#### Scenario: A person names a voice
- **WHEN** a person says who `Speaker A` is, and the agent renames that label
- **THEN** the recording's page shows the name, and the part counts one named voice

### Requirement: A recording job repeats no finished step

The job SHALL record each phase before the phase starts. After a restart it SHALL continue at the recorded phase, SHALL continue a partial download, and SHALL file one Source. A second request for the same address SHALL join the open job and SHALL add the parts that it asks for. After a slow download, the time limit, or a site or network that stopped answering, the service SHALL keep the partial files for one day.

#### Scenario: A restart during the download
- **WHEN** the service stops while half of a recording has arrived, and starts again
- **THEN** the job continues the download from the bytes that it holds, and one recording is filed

#### Scenario: A new request after a slow download
- **WHEN** a job ended because the download was too slow, and the person asks again within a day
- **THEN** the new job continues from the bytes that arrived

#### Scenario: The video while the sound downloads
- **WHEN** a call asks for `video` while a job downloads the sound of the same address
- **THEN** no second job starts, and the open job fetches the video after the sound

### Requirement: A recording job does not delay a save

The download and the join SHALL hold no writer and no vault lock. The job SHALL file the recording through the background write path, and SHALL retry when the store is busy or queued.

#### Scenario: A page save during a download
- **WHEN** a person saves a page while a recording downloads
- **THEN** the page save completes without waiting for the job

#### Scenario: The store is busy when the recording is ready
- **WHEN** the store is busy at the time the job files the recording
- **THEN** the job waits and tries again, and the downloaded file stays until it is filed

### Requirement: Recording jobs are bounded

One recording job SHALL run at a time for a vault, in a lane of its own. The service SHALL bound the number of open recording jobs, the time of a job, and the rate below which a download ends. After an HTTP 429 the job SHALL start no new step.

#### Scenario: A fourth request
- **WHEN** three recording jobs are open and a person asks for a recording of a fourth video
- **THEN** the service opens no job, and the part reads `not_fetched` and says that three recordings are waiting

#### Scenario: A download that is too slow
- **WHEN** a download stays below the least rate after the grace period
- **THEN** the service ends it, and the part reads `failed` and says how far the download came

### Requirement: A recording's part gives what the next call needs

A `present` recording SHALL carry its page and the path that `read_media` takes. A `pending` recording SHALL carry its phase and, during a download, the bytes that arrived and the size that the site states.

#### Scenario: An old record
- **WHEN** the job record has expired and the recording is kept
- **THEN** `sources.by_url` still lists the part as `present` with the page and the path

### Requirement: One removal takes every recording of the video

The removal of a video's Source SHALL take each recording with its original, its frames and its previews. It SHALL end an open recording job of that address, SHALL refuse what the job files afterwards and SHALL clear its folder after the child has ended.

#### Scenario: The person removes the saved video
- **WHEN** a person removes the Source of a video that has a sound and a video with labelled speakers
- **THEN** the removal plan names each of them
- **AND** after the person confirms, the files, the frames, the labelled words and the previews are gone

#### Scenario: The recording lands while the person confirms
- **WHEN** the recording is filed after the person opened the confirmation page and before they confirm
- **THEN** nothing is removed, and the page shows the set with the recording

#### Scenario: The person removes only one recording
- **WHEN** a person removes the Source of the kept sound
- **THEN** the video's Source, its captions, its comments, the kept video and an open comments job stay
- **AND** a later request for `speakers` labels the kept video

#### Scenario: A removal during the download
- **WHEN** a person removes the video's Source while its recording downloads
- **THEN** the job ends its child, files nothing and leaves no partial file

## MODIFIED Requirements

### Requirement: The resolver runs apart from the service

The service SHALL run each `media-text` read in a short-lived child process. The child SHALL receive only the canonical address, the row's extractor name, the step and its limits. A recording step SHALL also receive the row's recording values, the chosen formats and the path of the script runtime. The child SHALL run no other extractor, plugin or configuration, and it SHALL use no cookies. Its environment SHALL hold no Evermatter setting or secret.

#### Scenario: A link that tries to steer the resolver
- **WHEN** a link carries an option or a second address beside a valid video id
- **THEN** the child receives only the canonical address made from the id

#### Scenario: A link that asks for a higher quality
- **WHEN** a link to a video carries a quality option, and the person asks for the recording
- **THEN** the child receives the canonical address and the row's largest height, and nothing from the link's options

### Requirement: A reply states each part of a saved video

The reply of a `media-text` save, its acquisition ref and the `sources.by_url` reply SHALL list the parts `captions`, `comments` and `recording`. Each SHALL carry one state from `present`, `pending`, `failed`, `unavailable` and `not_fetched`. `present` SHALL mean that the part can be read now. `unavailable` SHALL mean that the site states that there are none. `failed` SHALL give its reason and the next call.

#### Scenario: The first reply
- **WHEN** a video with captions is saved and its comments are still loading
- **THEN** the reply lists `captions` as `present` and `comments` as `pending`
- **AND** `read_page` on the Source returns the caption text

#### Scenario: Captions above the supplied-text limit
- **WHEN** the captions are longer than the service accepts as supplied text
- **THEN** `captions` reads `pending` until the stored file is extracted, and `present` after that

#### Scenario: No comments came back
- **WHEN** the site states 5,000 comments and the read brings none
- **THEN** `comments` reads `failed`, and saving the link again asks for them again

#### Scenario: Nobody asked for the recording
- **WHEN** a video is saved without a request for its recording
- **THEN** `recording` reads `not_fetched`, and the part names the call that fetches it

### Requirement: Saving the link again fetches missing comments

When a Source holds the content of a `media-text` link and its `comments` part is `failed` or `not_fetched`, a save of that link SHALL report `already_saved` and open one comments job for that Source. It SHALL file no second Source of the video's text.

#### Scenario: Comments failed the first time
- **WHEN** the comments job failed and the person saves the same link again
- **THEN** the reply is `already_saved` with `comments` as `pending`
- **AND** the comments reach the first Source

## ADDED Requirements

### Requirement: A row offers its recording as data

A `media-text` row MAY carry `recording`, with the largest height, the largest size and, when its formats need the script runtime, the name of that runtime's settings. The pack check SHALL refuse `recording` on a row of another route. The service SHALL take these values from the row and SHALL NOT branch on the name of a platform. A request SHALL NOT raise them.

#### Scenario: A row without a recording
- **WHEN** a person asks for the recording of a link whose row carries no `recording`
- **THEN** the save runs as it does without the request
- **AND** the reply says that this site has no recording part

#### Scenario: A recording on another route
- **WHEN** the pack holds `recording` on a `direct-http` row
- **THEN** the pack does not load, and the error names the row

#### Scenario: A video above the largest height
- **WHEN** the site gives a video at 2160 pixels and at 1080 pixels, and the row's largest height is 1080
- **THEN** the service downloads the format at 1080 pixels

### Requirement: A recording is fetched only on request

`save_source` SHALL accept `recording: true` on a call that is only a link. The service SHALL then open one recording job for the canonical address, on the first save and on a later one. A save without it SHALL download no video and no audio. The first reply SHALL NOT wait for the recording.

#### Scenario: The first save asks for the recording
- **WHEN** a person saves a video link that is not yet saved, with `recording: true`
- **THEN** the reply is `saved_text_only` with `captions` as `present` and `recording` as `pending`

#### Scenario: A later request
- **WHEN** a video is saved with its captions, and the person saves the link again with `recording: true`
- **THEN** the reply is `already_saved` with `recording` as `pending`
- **AND** the service files no second Source of the video's text

#### Scenario: A plain save
- **WHEN** a person saves a video link without `recording: true`
- **THEN** the service downloads no video and no audio

#### Scenario: The request comes with a file
- **WHEN** a call carries `recording: true` and a file
- **THEN** the service refuses the call, and the error says to send the link alone

### Requirement: The recording is offered only where a Source can be removed

The service SHALL start a recording job only in the `personal` deployment column, for a row that is `on` there. The install SHALL also offer the removal of a saved Source. Elsewhere the service SHALL download nothing, and SHALL report `recording` as `not_fetched` with the reason.

#### Scenario: A hosted cell
- **WHEN** a hosted cell receives a video link with `recording: true`
- **THEN** it starts no resolver, downloads nothing and reports `saved_link_only` with the row's reason

#### Scenario: An install that cannot remove a Source
- **WHEN** a personal server that does not offer the removal of a Source receives a video link with `recording: true`
- **THEN** it saves the captions as before
- **AND** `recording` reads `not_fetched` and says that this install keeps no recording until it can remove one

#### Scenario: The owner turned the host down
- **WHEN** the owner's setting keeps a video host to the link, and a person asks for a recording from it
- **THEN** the service downloads nothing and reports `saved_link_only`

### Requirement: The recording fetch takes only what the site gives to anyone

A recording step SHALL read only the one item that the person named. It SHALL NOT use a login, a cookie, an attestation token or paid access, and it SHALL NOT answer a bot check. When the site gives no format without one of these, the service SHALL keep no file and SHALL say so in the part.

#### Scenario: The site asks for a sign-in
- **WHEN** the site gives the formats of a video only after a sign-in
- **THEN** the service sends no credentials and keeps no file
- **AND** `recording` reads `failed` with the neutral reason and the step to ask again later
- **AND** the captions and the comments that were saved stay `present`

#### Scenario: A live video
- **WHEN** the resolver's data says that the video is live
- **THEN** `recording` reads `unavailable` and says to ask again after the video has ended

#### Scenario: Only protected formats
- **WHEN** the site gives this session only protected formats
- **THEN** the service downloads nothing
- **AND** `recording` reads `failed` with the neutral reason and the step to ask again later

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
- **WHEN** the installed solver scripts are not the version that the installed resolver names
- **THEN** no recording step starts
- **AND** `recording` reads `not_fetched` and names the extra to upgrade

### Requirement: The service checks free disk before it downloads

The service SHALL admit a recording against free disk before it writes a byte of it. The admission SHALL cover everything that the job writes at its peak, from the size that the site states. A refusal SHALL name the free space, the floor and the size needed. The child SHALL stop at the admitted size.

#### Scenario: Too little free disk
- **WHEN** the site states a size that does not fit above the free-space floor
- **THEN** the service downloads nothing
- **AND** `recording` reads `failed` with the free space, the floor, the size needed and the step to free space and ask again

#### Scenario: The site states no size
- **WHEN** the site states no size and gives no bitrate for the chosen formats
- **THEN** the service asks for room for the row's largest size before it downloads

#### Scenario: The site gives more than it stated
- **WHEN** the download reaches the admitted size and the site still sends bytes
- **THEN** the child stops, the service keeps no file, and `recording` reads `failed` with that reason

#### Scenario: A video larger than the row allows
- **WHEN** the site states a size above the row's largest size
- **THEN** the job ends before the download, and the part states both sizes

### Requirement: The recording is the original of its own Source

The service SHALL file the recording as the original of a Source of its own, as it files an uploaded video. It SHALL NOT replace or overwrite the original of any Source. The existing media reads SHALL work on the recording without change.

#### Scenario: A frame at a named time
- **WHEN** the recording of a saved video is `present`, and an agent passes its path to `read_media` with `at_sec: 250`
- **THEN** the read returns the frame at 4:10 of the video

#### Scenario: An audio range
- **WHEN** an agent passes the same path to `read_media` as audio with a start and an end
- **THEN** the read returns the levels, the bands and the spectrogram of that range, and states that the codec is lossy

#### Scenario: The captions file stays
- **WHEN** a recording is filed for a video whose Source holds a captions file
- **THEN** the video's Source still has the captions file as its original

#### Scenario: The recording was evicted to a replica
- **WHEN** the recording's original is on a replica only, and an agent reads a frame
- **THEN** the read answers that the original is being restored, as it does for any evicted video

### Requirement: A kept recording names its video's Source

The write that files a recording SHALL also record in `recording_of` the Source of its video. No kept recording SHALL lack this link. The service SHALL find the recording of an address by this link, and SHALL NOT need the job's record for it. When the named Source is no longer live, or another Source now holds the captions, a save of the link SHALL set the link to the Source that the save returns.

#### Scenario: The service stops just after the filing
- **WHEN** the service stops after the recording is filed and before the job ends
- **THEN** the recording's page already names the video's Source
- **AND** the next start files no second Source

#### Scenario: The answer to the filing was lost
- **WHEN** a recording was filed, its job ended as `failed` because no answer came, and the person asks again
- **THEN** `recording` reads `present`, and the service downloads nothing

#### Scenario: The video's Source went to Trash
- **WHEN** a person moves the video's Source to Trash and saves the link again
- **THEN** the recording names the new Source, and the service downloads no video

#### Scenario: The same bytes are kept elsewhere
- **WHEN** another Source already keeps a file with the same bytes as the recording
- **THEN** the recording gets its own Source that names the video's Source

### Requirement: The recording is stored as the site gave it

The service SHALL join a separate video stream and audio stream into one file without re-encoding either. It SHALL keep a file only when the file opens, holds video and audio, and lasts as long as the site states. When it cannot join the streams, or the check fails, it SHALL keep no file and SHALL report `failed`.

#### Scenario: Two streams
- **WHEN** the site gives the video and the audio at 1080 pixels as two streams
- **THEN** the recording is one file that holds both, and the frame read and the audio read work on it

#### Scenario: A download that was not whole
- **WHEN** the joined file is shorter than the duration that the site states
- **THEN** the service keeps no file, and `recording` reads `failed` with the step to ask again

#### Scenario: No container holds both streams
- **WHEN** no container that the media reads accept holds the two streams that the site gives
- **THEN** the service keeps no file, and the part says that the streams cannot be joined without re-encoding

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

The recording's Source SHALL state the canonical address, the date of the download, and the resolver with its version. It SHALL state the height, the codecs and whether the service joined two streams. It SHALL say that the file is the site's encoding. It SHALL take the protection of the video's Source.

#### Scenario: An agent reads the recording's page
- **WHEN** an agent reads the page of a recording's Source
- **THEN** the page gives the address of the video, the date of the download, the resolver's version, the height and the codecs

#### Scenario: A video that is not public
- **WHEN** the video's Source is raw-protected because the video is unlisted
- **THEN** the recording's Source is raw-protected too

### Requirement: The recording takes the captions that the video's Source holds

When the Source that a recording names holds captions, the recording SHALL take those lines as its text and SHALL name that Source as their origin. The limit SHALL be the one that the service has for a transcript that gives a recording its text. The service SHALL NOT start speech recognition on such a recording by itself. When the captions cannot serve, the page SHALL say where the words are. Without captions, the service SHALL transcribe the recording as an uploaded video.

#### Scenario: A video with captions
- **WHEN** a recording is filed for a video whose Source holds captions
- **THEN** the recording's Source holds the same timed lines and names the video's Source as their origin
- **AND** no speech recognition runs

#### Scenario: Captions above the supplied-text limit
- **WHEN** the captions are longer than the service accepts as supplied text
- **THEN** the recording still takes them, and no speech recognition runs

#### Scenario: Captions that cannot serve
- **WHEN** the captions are over the limit, or the two pages have different readers
- **THEN** the recording is kept without text, and its page says that the words are in the video's Source
- **AND** no speech recognition runs

#### Scenario: A video without captions
- **WHEN** a recording is filed for a video whose Source holds only its details
- **THEN** the service transcribes the recording, and the recording's Source holds the spoken words

### Requirement: A recording job repeats no finished step

The job SHALL record each phase before the phase starts. After a restart it SHALL continue at the recorded phase, SHALL continue a partial download, and SHALL file one Source. A second request for the same address SHALL join the open job. After a slow download, the time limit, or a site or network that stopped answering, the service SHALL keep the partial files for one day.

#### Scenario: A restart during the download
- **WHEN** the service stops while half of a recording has arrived, and starts again
- **THEN** the job continues the download from the bytes that it holds, and one recording is filed

#### Scenario: A new request after a slow download
- **WHEN** a job ended because the download was too slow, and the person asks again within a day
- **THEN** the new job continues from the bytes that arrived

#### Scenario: A second request during the download
- **WHEN** a person asks again for a recording whose job is open
- **THEN** the reply lists `recording` as `pending`, and no second download starts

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
- **WHEN** three recording jobs are open and a person asks for a fourth recording
- **THEN** the service opens no job, and `recording` reads `not_fetched` and says that three recordings are waiting

#### Scenario: Comments during a download
- **WHEN** a recording downloads and a person saves another video link
- **THEN** that save and its comments job run without waiting for the recording

#### Scenario: A download that is too slow
- **WHEN** a download stays below the least rate after the grace period
- **THEN** the service ends it, and `recording` reads `failed` and says how far the download came

### Requirement: The recording part gives what the next call needs

A `present` recording SHALL carry its page and the path that `read_media` takes. A `pending` recording SHALL carry its phase and, during the download, the bytes that arrived and the size that the site states. A `not_fetched` recording SHALL name the call that fetches it when one exists.

#### Scenario: A recording that is ready
- **WHEN** the recording job has ended
- **THEN** `sources.by_url` lists `recording` as `present` with the page and the path

#### Scenario: A recording that is downloading
- **WHEN** an agent reads the acquisition ref while the download runs
- **THEN** `recording` reads `pending` with the phase, the bytes that arrived and the stated size

#### Scenario: An old record
- **WHEN** the job record has expired and the recording is kept
- **THEN** `sources.by_url` still lists `recording` as `present`

### Requirement: Asking again never fetches a second recording

When a recording of the address is kept, a request SHALL download nothing and SHALL report `recording` as `present`. When none is kept and no job is open, a request SHALL open one new job.

#### Scenario: The recording is already there
- **WHEN** a person asks for the recording of a video that has one
- **THEN** the reply lists `recording` as `present`, and the service calls the site for no file

#### Scenario: The first try failed
- **WHEN** the recording job failed for lack of disk, the person frees space and asks again
- **THEN** the service opens one new job, and `recording` reads `pending`

#### Scenario: A live video has ended
- **WHEN** `recording` read `unavailable` because the video was live, and the person asks again after it ended
- **THEN** the service opens one new job, and `recording` reads `pending`

### Requirement: One removal takes the recording with the video's Source

The `recording_of` field SHALL declare that its page goes with the page that it names. Removal of the video's Source SHALL then take the recording with its frames and its previews, whatever state the recording job reached. Removal SHALL end an open recording job of that Source, SHALL refuse what the job files afterwards and SHALL clear its folder after the child has ended.

#### Scenario: The person removes the saved video
- **WHEN** a person removes the Source of a video that has a recording
- **THEN** the removal plan names the recording
- **AND** after the person confirms, the recording's original, its frames and its previews are gone

#### Scenario: The recording lands while the person confirms
- **WHEN** the recording is filed after the person opened the confirmation page and before they confirm
- **THEN** nothing is removed, and the page shows the set with the recording

#### Scenario: The person removes only the recording
- **WHEN** a person removes the recording's Source
- **THEN** the video's Source, its captions, its comments and an open comments job stay
- **AND** `recording` reads `not_fetched`, and a new request files a new recording

#### Scenario: A removal during the download
- **WHEN** a person removes the video's Source while its recording downloads
- **THEN** the job ends its child, files nothing and leaves no partial file

### Requirement: The recording does not stand in for the video's text

The service SHALL NOT count the recording's Source among the Sources of the video: not in the earlier-save check, the `captions` part, the comments job or the list of `sources.by_url`. The `recording` part SHALL give it.

#### Scenario: Captions appear after the recording
- **WHEN** a video without captions has a recording, the site now gives captions, and the person saves the link again
- **THEN** the service reads the captions and files them as the video's text

#### Scenario: A recording without captions
- **WHEN** a video's Source holds only its details and the video has a recording
- **THEN** `captions` does not read `present` because of the recording

#### Scenario: Comments arrive after the recording
- **WHEN** the comments job of a video ends after its recording was filed
- **THEN** only the video's Source gets the `discussion` pointer

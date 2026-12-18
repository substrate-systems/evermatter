# Tasks

Each task names its proof as the behaviour that it shows.

## 1. Checks before the build

- [ ] 1.1 On a personal server, install plain `yt-dlp`, `yt-dlp-ejs` and `deno`, with no ffmpeg program, no cookie and no plug-in. Download one short public video at or below 1080 pixels as two streams, and join them with PyAV. Run the recording steps under the child's limits, in JIT-less mode. Proof: both streams arrive with no sign-in and no token. The joined file answers a frame read and an audio read. Deno starts under the limits. When one of these fails, stop and report before any other task.
- [ ] 1.2 Compare the released `remove-saved-source` with the six points of design D2. Proof: a note in this change lists each point with the released behaviour that meets it, or the point that this change must follow differently.
- [ ] 1.3 Confirm the licence of `yt-dlp-ejs` and of `deno` from their own files at the pinned version. Proof: the licence notices of the release list both, and neither package is under the GPL. The proof does not cover `av`, whose bundled libraries are old debt (design D11).

## 2. Row and packages

- [ ] 2.1 Add the `recording` attribute to a `media-text` row, with its three values and the pack check. Give the YouTube row its values. The name of the script runtime's settings comes from the row only. Proof: the pack refuses `recording` on a row of another route, and a row without `recording` starts no recording job.
- [ ] 2.2 Add the `recording` extra with `yt-dlp-ejs` and `deno`, and lock `yt-dlp-ejs` to the version that the locked yt-dlp names. Add the extra to the managed `standard` profile and to the personal server images. Proof: a fresh managed install fetches a recording with no manual step, and a hosted image holds neither package.
- [ ] 2.3 Compare the installed solver scripts with the installed resolver before a recording step. Proof: with a solver version that the resolver does not name, no child starts, and `recording` reads `not_fetched` with the extra to upgrade.

## 3. Child

- [ ] 3.1 Add the `formats` step with the script runtime, the JIT-less mode and the format choice. Proof: for a video that the site gives at 2160 and 1080 pixels, the step returns the 1080 format, the audio track marked as the original although a dub has a higher bitrate, the stated size and the duration. Without that mark it returns the default track and says so.
- [ ] 3.2 Add the `recording` step with its file limit and its progress file. Proof: the step writes exactly the chosen formats into the job's folder, stops at the admitted size, and continues a partial file on a second run.
- [ ] 3.3 Keep the text and comments steps as they are. Proof: a caption read and a comments read start no script runtime.
- [ ] 3.4 End the script runtime with the child. Proof: at the time limit and at a service stop, no process of the recording step is left. After a kill of the service process alone, the child and the runtime end too.

## 4. Job

- [ ] 4.1 Add the recording job as a third kind in the record store, with its six phases, its lane and its cap. Proof: one recording downloads at a time, a fourth request reads `not_fetched` with the reason, and a save with its comments job runs during a download.
- [ ] 4.2 Add the disk check after the `formats` step, and the quick check in the request. Proof: with too little free disk, no byte of the recording is written, and the part names the free space, the floor and the size needed.
- [ ] 4.3 Join two streams with PyAV into one container without re-encoding, and check the result. Proof: the joined file holds the packets of both streams unchanged, and a file that is shorter than the stated duration is not kept.
- [ ] 4.4 Add the `recording_of` field with its writer and its removal value, and file the recording with it, its title, its protection and its provenance. Proof: no read ever shows a filed recording without the link. The page states the address, the date, the resolver's version, the height, the codecs and the choice of the audio track. A filing whose bytes another Source already keeps still makes its own page.
- [ ] 4.5 Let the media worker take a recording's text from the captions of the Source that `recording_of` names. Proof: captions below and above 100,000 characters each reach the recording, with `text_from`. With speaker labels on by default, with captions over the worker's limit and with other readers, no speech recognition runs. A video without captions is transcribed.
- [ ] 4.6 Add the folder of a recording job to the removal registry of places. End the child when the job's record closes. Proof: after a removal during a download, no child runs and the state directory holds no file of the job.
- [ ] 4.7 Adopt an open recording job at a start. Proof: a stop in each phase, and a lost answer of the filing with an expired hold, each end with one recording's Source that names the video's Source.
- [ ] 4.8 Keep the folder for one day after a slow download, the time limit, or a site, a network or a store that did not answer. Proof: the next request within the day continues from the bytes that are there. After the day, the folder is gone.

## 5. Request and replies

- [ ] 5.1 Add `recording` to `save_source` for a call that is only a link. Proof: the first reply comes within the usual wait with `recording` as `pending`, and a call without the argument downloads no video.
- [ ] 5.2 Add the `recording` part to the save reply, the acquisition ref and `sources.by_url`. Proof: each of the five states appears with its reason and its next step, as the two tables of design D10 list them.
- [ ] 5.3 Keep each Source with `recording_of` out of the Sources of the address: the earlier-save check, the `captions` part, the comments job and the list in `sources.by_url`. Proof: the comments job writes no pointer on the recording's page, and a video without captions that has a recording gets its captions on a later save, once the site gives them.
- [ ] 5.4 Make a save of the link correct a link that is out of date, and make a repeated request fetch nothing. Proof: after the video's Source went to Trash and the link was saved again, `recording_of` names the new Source. A request for a video that has a recording calls the site for no file.
- [ ] 5.5 Refuse the recording where it is not offered. Proof: a hosted cell, and an install where removal is not offered, each download nothing and give their reason.

## 6. Agent text

- [ ] 6.1 Update the shipped skill and the tool text, then regenerate the plugins and the capabilities page. Proof: a fresh agent session is asked what a saved video shows at a named time. It asks for the recording, reads the frame and cites the recording's Source.
- [ ] 6.2 Add the user note.

## 7. Proof

- [ ] 7.1 Test through the MCP tools with a fake resolver: a first save with the request, a later request, each row of the failure table, a live video that a later request fetches after it ended, only protected formats, and a caller who may not read the recording's page.
- [ ] 7.2 Test that a hostile link cannot change the child's address, extractor, formats, height or environment in a recording step.
- [ ] 7.3 Test on a served store-mode vault: a page save during a download, a busy and a queued store at the filing, and a restart in the download and just after the filing.
- [ ] 7.4 Test removal with `remove-saved-source` on each path of the table in design D9: in each phase, after a job that ended `failed`, after the recording landed, and the recording alone. Proof: no path leaves a recording whose video's Source is removed. After a removal of the recording alone, the comments job of the video still ends, and a new request files a new recording.
- [ ] 7.5 Run the real resolver once against a short public video before release: the recording is filed, a frame read and an audio read answer, and the page states its provenance.
- [ ] 7.6 After release, start a fresh agent session in a chat app on the live service. Ask what a saved video shows at a named time, and how a named passage sounds. Use a question that needs no recording, and a private video, beside the expected steps.

# Tasks

Each task names its proof as the behaviour that it shows. All of them wait for `choose-video-text-parts` and for the release of `remove-saved-source`. Tasks 1.1 and 1.2 can run earlier.

## 1. Checks, row and packages for recordings

- [ ] 1.1 On a personal server, install plain `yt-dlp`, `yt-dlp-ejs` and `deno`, with no ffmpeg program, no cookie and no plug-in. Download one short public video at or below 1080 pixels as two streams, and its sound alone. Copy each with PyAV, under the child's limits and in JIT-less mode. Proof: the streams arrive with no sign-in and no token. The files answer a frame read and an audio read, and the sound counts as sound. When one of these fails, stop and report before any other task below.
- [ ] 1.2 Extend removal by the three points of design D2. While `remove-saved-source` is not released, edit its design, spec and tasks. After that, change the released behaviour. Proof: its spec, or a test on the released code, shows each point.
- [ ] 1.3 Confirm the licence of `yt-dlp-ejs` and of `deno` from their own files at the pinned version. Proof: the licence notices of the release list both, and neither package is under the GPL. The proof does not cover `av`, whose bundled libraries are old debt (design D9).
- [ ] 1.4 Add `sound`, `video`, `speakers` and the `recording` values to the row. Proof: the pack refuses one of these parts without `recording`, and the name of the script runtime's settings comes from the row only.
- [ ] 1.5 Add the `recording` extra, and lock `yt-dlp-ejs` to the version that the locked yt-dlp names. Add it to the managed `standard` profile and to the personal server images. Proof: a fresh managed install fetches a recording with no manual step, and a hosted image holds neither package. With solver scripts that the resolver does not accept, no download starts and the part names the extra to upgrade.

## 2. The fetch and the recording job

- [ ] 2.1 Add the `formats` step. Proof: for a video that the site gives at 2160, 1080 and 480 pixels, the step returns the best format at or below each asked height. For `sound` it returns no picture. It takes the track marked as the original although a dub has a higher bitrate, and says when it took the default track.
- [ ] 2.2 Add the `recording` step with its file limit and its progress file. Proof: the step writes exactly the chosen formats into the job's folder, stops at the admitted size, and continues a partial file on a second run.
- [ ] 2.3 End the script runtime with the child. Proof: at the time limit and at a service stop, no process of the recording step is left. After a kill of the service process alone, the child and the runtime end too. A caption read and a comments read start no script runtime.
- [ ] 2.4 Add the recording job with its six phases, its list of wanted parts, its lane and its cap. Proof: one recording downloads at a time, and a fourth request reads `not_fetched` with the reason. A request for the video joins the open job of the sound.
- [ ] 2.5 Add the disk check after the `formats` step, and the quick check in the request. Proof: with too little free disk, no byte of the recording is written, and the part names the free space, the floor, the size needed and what can help.
- [ ] 2.6 Copy the streams with PyAV into one container without re-encoding, and check the result. Proof: the file holds the packets of each stream unchanged, and a file that is shorter than the stated duration is not kept.
- [ ] 2.7 File the recording as a kept page, with its title, its protection and its provenance. Proof: no read ever shows a filed recording without the link. The page states the facts of design D8. A filing whose bytes another Source already keeps still makes its own page.
- [ ] 2.8 Give a recording no text while the spoken words are kept elsewhere. Proof: with captions in the video's language, of any length, and with speaker labels on by default, no speech recognition runs. Without captions, or with a translation alone, the first recording is transcribed and the second is not.
- [ ] 2.9 Adopt an open recording job at a start. Keep the folder for one day after a slow download, the time limit, or a site, a network or a store that did not answer. Proof: a stop in each phase, and a lost answer of the filing with an expired hold, each end with one recording. The next request within the day continues from the bytes that are there.
- [ ] 2.10 End the child when a removal closes the job's record, and clear its folder. Proof: after a removal during a download, no child runs and the state directory holds no file of the job.

## 3. The parts of a recording

- [ ] 3.1 Answer `sound` and `video` from the kept recordings. Proof: each row of the first table in design D10, with nothing replaced and no second download of what is there.
- [ ] 3.2 Bring `speakers` through the media worker. Proof: with a kept recording, the site gets no call. Without one, one sound is fetched and one transcription runs. The captions do not change. With no labels set up, nothing is fetched. When labels fail, the part reads `failed`.
- [ ] 3.3 Give the number of voices and of named voices. Proof: a video whose title names its guests still reads `Speaker A` and `Speaker B`. A person names a voice in the chat, and the sentence counts it. A search by that name then finds the recording, and a search by video file type finds the whole video. A search that matches the captions and a frame gives one hit with that frame and its time.
- [ ] 3.4 Add the sentences and the failures of design D8. Proof: each failure row appears with its next step, and no sentence hides a part that did not come.
- [ ] 3.5 Test removal with `remove-saved-source` on each path of the table in design D7, and the removal of one recording alone. Proof: no path leaves a kept page whose video's Source is removed. After the removal of one recording, the comments job still ends and a new request files a new recording.

## 4. Agent text and proof for recordings

- [ ] 4.1 Update the skill and the tool text, regenerate the plugins and the capabilities page, and add the user note. Proof: a fresh agent session on a real model gets a question on what is shown, how it sounds and who spoke, and one that needs no recording. It asks for the least that answers, and cites the right page.
- [ ] 4.2 Test through the MCP tools with a fake resolver: a live video that a later request fetches after it ended, only protected formats, a caller who may not read the recording's page, and a hostile link that tries to change the formats, the height or the environment of the child.
- [ ] 4.3 Test on a served store-mode vault: a page save during a download, a busy and a queued store at the filing, and a restart in the download and just after the filing.
- [ ] 4.4 Run the real resolver once against a short public video before release: the sound, then the speakers, then the video at a smaller height. The frame read and the audio read answer, and each page states its provenance.
- [ ] 4.5 After release, start a fresh agent session in a chat app on the live service. Ask what a saved video shows at a named time, how a passage sounds and who said a sentence. Include a question that needs no recording, and a private video.

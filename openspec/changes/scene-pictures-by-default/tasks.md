## 1. Default

- [x] 1.1 Read the setting from the environment, then the config file, then the default for a personal server or a Cloud cell.
- [x] 1.2 Leave earlier videos alone at start-up, and let their recovery finish without pictures.
- [x] 1.3 Update `docs/deployment.md` and `README.md`, and add the user note.
- [x] 1.4 Add `scripts/measure_video_scene_pictures.py`, which reports time, memory, pictures and bytes for one video.
- [x] 1.5 Cut recordings by topic at home by default. Test the default and its way back.

- [x] 1.6 Run no model in an index run, a background build or a freshness check for a recording whose stored parts are current.
- [x] 1.7 Switch nothing on by default while the config file cannot be read.
- [x] 1.8 Keep both parts off in a hosted cell, and read no video again at each start because text recognition is missing.
- [x] 1.9 Queue the topic cut of a recording that is edited, moved or recovered, and let the store alone cut a video after the text of its pictures. Keep the stored parts at the move into the store.
- [x] 1.10 Make the pictures of a moved, renamed or recovered video at its new path, without a restart.
- [x] 1.11 Cut a video again when its pictures are read while the store still prepares the first cut.
- [x] 1.12 Correct the Purpose of both base specs, which called these parts off by default.

## 2. Release

- [ ] 2.1 Time the whole background job of a one-hour video on a computer without a graphics card: detection, text recognition, picture vectors, transcript and topic cut. Record the peak memory of the server and the media process together, and how long a note that is saved during the cut waits for its vectors, and how long a search and a save take before and during the cut. If the two new parts take longer than the video itself, lower the limit of pictures or the number of windows. If they add more than 1 GB to the peak, let the server make the second cut in a vault of files too.
- [ ] 2.2 Measure the memory of the scene pass and of the topic cut in a Cloud cell. Switch them on there if the cell keeps its reserve.
- [ ] 2.3 Give a vault in the store a way to make the scene pictures of earlier videos, and to bring both parts to all earlier files in one run.

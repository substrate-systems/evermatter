## 1. Image content

- [x] 1.1 Add `kind: "image"` to `read_media`, returning stored images as MCP image content through the original-download custody and release checks
- [x] 1.2 Refuse undecodable formats, oversized images and Cloud cells that have not selected the `images` engine with an error that names the download route
- [x] 1.3 Test that an agent receives an upright, downscaled photo and that the stored original is unchanged
- [x] 1.4 Decode only the registry's image formats, outside the shared recovery slots, one image at a time
- [x] 1.5 Let the caller choose the size up to the original and a crop region; take defaults and the inline and per-call limits from settings, with no image count or size ceiling in code

## 2. Short download links

- [x] 2.1 Map each HTTPS grant to a random id in the process that serves `/download`
- [x] 2.2 Answer an unknown or expired id with `DOWNLOAD_LINK_EXPIRED`
- [x] 2.3 Prefer the HTTPS delivery in `transfer_artifact`
- [x] 2.4 Test that a short link serves the exact original bytes

## 3. Video frame size

- [x] 3.1 Let the caller's `max_side` on `read_media` set the video frame long side up to `"original"`, defaulting to the `video_frames_max_side` setting
- [x] 3.2 Make the frame cap the `video_frames_tool_cap` setting, keep `EXOMEM_VIDEO_FRAMES_TOOL_CAP` as its override, and bound returned frames by the image view byte settings
- [x] 3.3 Report `max_side_effective` and `not_shown`; keep Cloud at its worker's fixed edge and report it

## 4. Camera raw

- [x] 4.1 Decode `.dng` through LibRaw in `image_codecs`, full size and upright, refused before demosaic past the pixel ceiling, and list it in the image registry
- [x] 4.2 Give the caption model the decoded image instead of the path
- [x] 4.3 Add a synthetic portrait DNG to the media samples and the Cloud image gate

## 5. Finding the view from search

- [x] 5.1 Give a search result with a picture or video hit the next action with state `media_view`: the complete call that shows the first hit, and the download call in its text
- [x] 5.2 Offer no such move on a surface that withholds the hit's kind, and test that an agent who follows the move as written sees the picture

## 6. Cloud decode in a bounded child

- [x] 6.1 Decode every Cloud image view in a bounded child process with the fixed memory budget, the pixel ceiling and the request's deadline, never in the serving process; the parent owns the deadline, kills a still-running child before releasing the decode slot, and maps a failed fork or a full spool filesystem to ORIGINAL_UNAVAILABLE
- [x] 6.2 Hand the original to the child as its seekable stdin — an unlinked file in the disk-backed image-view store — so a killed process leaves nothing behind
- [x] 6.3 Reserve the image budget in media admission only on cells that deploy the engine, keep it out of every other cell's verdict context, and refuse an `images` override in `EVERMATTER_MEDIA_BUDGETS`
- [x] 6.4 Raise the cell pod's memory request and limit in cellctl by the budget divided by the admission fraction, and refuse the engine where the pinned node cannot fit the raise — without flapping a rendering cell, holding decisions on a failed read, and checking the cells sharing one node together in a stable order
- [x] 6.5 Withhold each `read_media` action on Cloud unless its engine is selected — image, video, preview — so the search `media_view` move never spells a read the cell refuses
- [x] 6.6 Apply the approved-review follow-up batch for spool hygiene, the raise comment, the plain refusal that names the download route, the timing seams and the fleet-read assertion

## 7. Acceptance

- [x] 7.1 After release, show two stored photos through `read_media` in Claude and confirm the model describes them
- [ ] 7.2 After the ChatGPT connector refresh, show the same two photos in ChatGPT

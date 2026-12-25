# Tasks

## 1. Address and row

- [x] 1.1 Bring `canonical_url`, `id_from` and `id_shape` into `link_providers.py` from the Cloud captions branch, and use the canonical address for the duplicate lookup, the open-job join and the link record.
- [x] 1.2 Add the `media-text` route, the `resolver` attribute and the YouTube row. Refuse a `media-text` row that is `on` outside `personal`.
- [x] 1.3 Make cellctl read the route set from the package instead of its own copy.

## 2. Resolver

- [x] 2.1 Move the shared yt-dlp code out of `link_save.py` into `link_resolver.py`. `evermatter save` changes only in how it reads caption lines.
- [x] 2.2 Add the child with its limits, its environment, the caption choice and the two steps.
- [x] 2.3 Add the `link` extra to the managed `standard` and `media` profiles.

## 3. Save

- [x] 3.1 File the text document with its header, link record and supplied text, and add the `saved_text_only` outcome. File the details of a video without captions as a `citation-record`.
- [x] 3.2 Add the comments job with its four phases, its lane, its cap, the discussion page and the pointer write.
- [x] 3.3 Add `parts` to the reply, the acquisition ref and `sources.by_url`, and fetch missing comments on a repeat save.

## 4. Agent text and follow-ups

- [x] 4.1 Update the shipped skill and tool text, then regenerate the plugins and the capabilities page.
- [x] 4.2 Fix the open documentation and generator follow-ups of the media-reading work, and archive `regenerate-the-pending-connector-digest`.
- [x] 4.3 Add the user note.

## 5. Proof

- [x] 5.1 Test through the MCP tools with a fake resolver: captions, a dubbed video whose audio and caption codes differ (`en-US` and `en`), only a foreign uploader track, captions over the supplied-text limit, no captions and then captions, an extractor error, a 429, the time limit, missing yt-dlp, two share links, a queued save, a restart in each phase of the comments job, a repeat save after failed comments, and a page save while comments load.
- [x] 5.2 Test that a hostile link cannot change the child's address, extractor or environment.
- [x] 5.3 Run the real resolver once against a public dubbed video before release. Done on 2026-12-18 with one automatic track and one uploader's track: both came in the video's language, with no repeated line.
- [ ] 5.4 After release, save the acceptance video on the live service from its link, its title and a screenshot, and have a fresh agent session answer questions about it, with off-script turns.
- [x] 5.5 Test the save, the comments job, a restart in two phases, a repeat save after failed comments, and a busy or queued store on a served store-mode vault (`tests/test_link_acquisition_media_text_store.py`).

## Why

A person asks a question that other people have answered on video: "what do owners say about this headphone after a year?" Today an agent can read a video only when the person pastes its link. It cannot look for videos, so the person must search, choose and paste. The answers that matter most often sit in the comments: owners who report faults, agree or disagree.

## What Changes

- A new read-only operation finds videos for a question. It returns candidates with title, channel, length, date, views and link. It saves nothing.
- The agent chooses the videos that fit the question and saves each through `save_source` with the parts it needs: captions first (the site's automatic captions are good enough), then comments. `choose-video-text-parts` provides those parts.
- Each reply states the cost of the question so far, and the estimated cost of the next step, before the agent spends it.
- On a personal server, the search runs in the contained resolver child (yt-dlp), at no cost and with no login. On Cloud, it runs through the swappable supplier and counts against the account's credit allowance.
- The shipped media skill describes the research order: search, captions, comments, then an answer that cites each video and separates what the videos claim from what commenters report.

## What stays the same

- Nothing is saved without a `save_source` call.
- Cloud keeps YouTube to text only, and other platforms stay provider rows.
- The supplier, the allowance, the reservation before a paid call and the over-cap behaviour stay as `transcribe-youtube-links-on-cloud` defines them.

## Capabilities

### New Capabilities

- `video-research`: finding videos for a question, the cost statement, and the research order an agent follows.

## Impact

- Code: the resolver child (a `search` step beside `text`), the link provider pack (a `search` part per row), the Cloud supplier adapter, one new read operation, the shipped media skill and its generated files.
- Order: after `ingest-media-links` and `choose-video-text-parts`. On Cloud, after `transcribe-youtube-links-on-cloud`.
- Cost on Cloud: each search page, transcript, and page of comments or replies costs credits at the prices of the supplier row in the provider pack. Comments and replies cost the most, so the skill reads them only when the question needs them.
- Risk: yt-dlp's search is unofficial, so it breaks when the site changes, as the captions reader does today.

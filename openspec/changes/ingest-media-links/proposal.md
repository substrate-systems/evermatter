# Proposal

## Why

A person who shares a video link wants to talk about the video. Today `save_source(title, url)` keeps only the link, on every deployment. The person must download the file, upload it, or describe the video to the agent.

Most of what the conversation needs is text: the captions, the title, the uploader, the chapters, the description and the comments. A personal server can read that text from the person's own connection when the person asks for it. It needs no video download.

## What Changes

- A new route `media-text` joins the closed route set. On a personal server, it reads a video's details and captions with yt-dlp in a short-lived child process, and files them as one Source with timed lines.
- The comments, with replies, follow as a second job. The service files them as a discussion page, then points the Source to it. The first reply never waits for them.
- YouTube gets its own host row on that route: `on` for `personal`, `link-only` for `hosted` and `business`.
- A host row may name one canonical address for every link form of an item, so all share links to one video reach one Source.
- A new outcome `saved_text_only` says that the Source holds the work's text and not its media.
- The save reply and `sources.by_url` give the state of the captions and of the comments, with a reason and the next call.
- Saving the same link again fetches the comments when an earlier read did not bring them.
- `evermatter save` and the service share one resolver module.
- The managed install profiles `standard` and `media` include the `link` extra.

## What stays the same

- No video or audio is downloaded on this route. No cookie or login is used.
- Evermatter Cloud still keeps only the link. `transcribe-youtube-links-on-cloud` adds a supplier for the same document later.
- Instagram, Facebook, X and TikTok stay `link-only` until each is tested.

## Reuse

yt-dlp already ships as the `link` extra. The canonical address, the `saved_text_only` outcome and the text original come from the unmerged captions work for Cloud. The comment reduction, the discussion page and the `discussion` pointer already exist for `evermatter save --file`.

The custom part is the child process, the second job and the state of each part. The added upkeep is yt-dlp updates, which ship in ordinary releases.

## Capabilities

### Modified Capabilities

- `link-acquisition`: the route, its exception to the origin-fetch rules, the canonical address, the outcome, the comments job, its bounds and the state of each part.

## Impact

- Code: `link_providers.py`, `link_acquisition.py`, `link_save.py`, `link_discussion.py`, `sources_by_url.py`, `service_upgrade.py`, and the new modules `link_resolver.py`, `link_resolver_child.py`, `media_text.py`, `link_comments.py` and `document_forms.py`.
- Data: the YouTube row in `link-providers.yaml`. No stored-data migration.
- Dependency: `acquire-sources-from-links` archives before this change does, because this change modifies its requirements.

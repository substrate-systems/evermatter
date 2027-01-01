# Proposal

## Why

A save of a video keeps its comments up to one count: the owner's setting, or 1,000. Two requests have no answer today. A person wants more than that for one video. Or they saved a video on its first day, and the discussion came later.

Two ways exist, and each has a gap. `read_public_page` pages through a video's comments and can sort them by date, but it needs a key for a paid supplier, files nothing and is off on Cloud. `evermatter save --file` keeps a whole discussion, but it needs the person's own computer and a download. Raising the owner's setting changes every video, and it does nothing for one that is already saved.

## What Changes

- `save_source` with the link of a video takes `options.comments: "all"`. The service then reads the comments that the site ranks highest and after them the newest, up to 10,000 in all. The reply gives the number kept and the number that the site states. The same call works at the first save and at any later time.
- For a saved video the call always reads the site again, and files what came as a new discussion page with its own date. The earlier page stays, and the Source names both.
- When the site stated more comments than a plain save kept, the reply names this call.
- The shipped media skill tells the agent to say where viewers agree, where they dispute the video and what they add.

## What stays the same

- A save without the option reads what it reads today.
- At most five replies are kept in each thread, and comments are read one video at a time, for at most 11 minutes.
- The service reads comments only where it reads them today. Nothing is switched on for Cloud.

## Capabilities

### Modified Capabilities

- `link-acquisition`: reading all comments of one video on request, and the pages of earlier reads.

## Impact

- Code: `public_tools.py`, `commands.py`, `link_acquisition.py`, `link_comments.py`, `link_discussion.py`, `media_text.py`, `link_resolver_child.py` and `add.py`.
- Vocabulary: `discussion` in `page-fields.yaml` gets `shape: list`. A page that holds one value is read as a list of one.
- Shipped texts: the media skill, the tool text, the generated plugins and a user note.
- `remove-saved-source` already takes every page that `discussion` names. Its test for several comments pages uses a video from this change.
- The changes `acquire-sources-from-links` and `ingest-media-links` are archived before this one, because it modifies their requirements.

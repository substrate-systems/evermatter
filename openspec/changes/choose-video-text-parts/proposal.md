# Proposal

## Why

`ingest-media-links` keeps a saved video's captions and comments as text. It makes both choices itself: one caption track and one count of comments. Some questions need another choice:

- what the comments below the first thousand say;
- how the site's own automatic captions differ from the uploader's;
- the words alone, without the comments.

An agent has no way to ask for that, at the save or later.

## What Changes

- `save_source` takes one more argument, `parts`, beside a video link. It names what the question needs: `captions` or `comments`, each with its own limits. The same call works at the first save and at any later time.
- **Captions:** the uploader's track, the automatic one, or both. Today's choice stays the default. Two tracks stay on two labelled pages, and a search gives one hit for the video.
- **Language:** when the site does not settle which language is spoken, the call may name it.
- **Comments:** a larger count for one video, or the replies, also when a discussion is already saved. The earlier discussion stays, with its own date.
- **The agent weighs the comments.** It says where viewers agree, dispute or add something, apart from what the video claims, and how many it opened.
- Each reply leads with one plain sentence for the person, and gives each part its state, its reason and its next step. It claims only what the service can tell.
- A further caption track names the video's Source in a new field, `kept_with`, from the write that files it.
- The provider pack names the parts and their limits, and each row says what its site offers. It also says what a save without `parts` brings in each kind of deployment. Hosted and business ones leave the comments out, and bring replies only on request.
- A supplier can be swapped without a change to a saved page, and each text that a supplier gave names it.

## What stays the same

- On a personal server, a save without `parts` brings the words and the default count of comments with their replies.
- The containment of the resolver child. Its `text` step takes two more checked values, the track and a language tag. It uses no login, cookie or token.
- A Source holds one original, and nothing overwrites a caption track or a discussion.
- A hosted or business deployment fetches nothing from a video site. The request, the parts and their states are the same there (design D8).
- A video that an earlier release saved needs no migration (design D5).

## Reuse

- More comments and a further caption track use the comments job of `ingest-media-links`.

The custom part is one argument, one list in the provider pack, two page fields and one last step of a search. The step that shows a frame as its video does not fit, because it runs before the filters (design D4).

## Capabilities

### Modified Capabilities

- `link-acquisition`: the request for parts and the pack's list of them, the caption tracks, larger comment reads, the supplier, how an agent weighs comments, the sentence and the states of a reply, the pages that are kept with a video, and one search hit for one video.

## Impact

- Code: `link_providers.py`, `link_resolver.py`, `link_resolver_child.py`, `media_text.py`, `link_acquisition.py`, `link_comments.py`, `link_discussion.py`, `sources_by_url.py`, `public_tools.py`, `page_fields.py`, `commands.py` and `memory_context.py`.
- Data: in `link-providers.yaml`, `parts` and `suppliers` at the top and on the YouTube row, and `plain_save` and `replies` in each column; the `kept-with` and `caption-track` rows in `page-fields.yaml`. `discussion` may hold more than one link. No stored-data migration.
- Dependency: `ingest-media-links` is built and archived before this change, because this change modifies its requirements. Nothing here waits for the removal of a saved Source. Task 3.3 extends that removal to these pages.
- `fetch-recording-on-request` builds on this change and adds its parts to the same request.

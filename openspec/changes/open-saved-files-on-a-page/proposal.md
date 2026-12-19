## Why

An agent quotes a moment in a saved recording, video, image or PDF and wants to show it. Today `download_files` gives a raw download link that dies within minutes. On a phone, a person gets a file to save instead of the moment to hear or see. A claim should lead to its source in one tap, and the address in a note should still work next year.

## What Changes

- **A page for one saved file.** A personal server serves `/open/<page id>`. The page plays or shows the file at the quoted moment and offers the download. A PDF opens in the browser's own viewer at the quoted page.
- **A lasting address.** It holds the stable id of the memory page and the moment, never a path or a title.
- **Two ways in.** The first click works without a sign-in, through a grant that lives 15 minutes. After that, the same address asks for the owner's sign-in and remembers that browser.
- **A browser session that can only view.** Every other route refuses it, and the owner can end it.
- **The existing call gives the link.** `download_files` takes a moment: `start_sec` and `end_sec`, or `pdf_page`. `read_media` offers the same link where it offers a person a link today.
- **No empty promise.** A reply gives the link only after the server has opened the file or started to bring it back from storage.
- **The page shows the wait.** While the server checks a large file, the page shows the progress. Then it opens the file by itself.

The raw download link stays in the reply for an agent that fetches the bytes itself.

**Depends on** the change `prove-a-large-file-once`. It checks each version of a large file once, and answers when a file is still being checked. The tasks name what can start before it lands.

## Capabilities

### New Capabilities

- `saved-file-page`: the page, its address, the two ways in, the browser session, what the page shows, and how an agent gets the link.

### Modified Capabilities

- `audio-moments`: the audio excerpt is for the agent. The person gets the page link. The excerpt link also opens the file and compares its size first.
- `disclosure-evidence`: one receipt covers an opened file, not each byte range.

## Impact

- Code: `server_transfer.py`, `session_oauth.py`, `auth_sessions.py`, `artifact_recovery.py`, `media_store.py`, `upload_tokens.py`, `commands.py`, `image_view.py` and `public_tools.py`.
- One static page file. No new dependency, table or setting.
- `download_files` gains three optional arguments, so clients that cache the tool list need a refresh.
- Docs: the download guide, the deployment guide, the tool reference, and the shipped skill with its media skill.
- Evermatter Cloud keeps its signed-in download link in this change.

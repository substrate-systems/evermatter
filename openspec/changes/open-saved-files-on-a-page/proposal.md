## Why

An agent quotes a moment in a saved recording, video, image or PDF and wants to show it. Today `download_files` gives a raw download link that dies within minutes. On a phone, a person gets a file to save instead of the moment to hear or see. A claim should lead to its source in one tap, and the address in a note should still work next year.

## What Changes

- **A page for one saved file.** A personal server serves `/open/<page id>`. The page plays or shows the file at the quoted moment and offers the download. A PDF opens in the browser's own viewer at the quoted page.
- **A lasting address.** It holds the stable id of the memory page and the moment, never a path or a title.
- **Two ways in.** The first click works without a sign-in, through a grant that lives 15 minutes. After that, the same address asks for the owner's sign-in and remembers that browser.
- **A browser session that can only view.** Every other route refuses it, and the owner can end it.
- **The existing call gives the link.** `download_files` takes a moment: `start_sec` and `end_sec`, or `pdf_page`. `read_media` offers the same link where it offers a person a link today.
- **No empty promise.** A reply gives the link only after the server has opened the file.
- **The saved bytes.** Before it sends a file, the page checks once, in the background, that the bytes are the saved ones. It shows the progress of a large file.

The rest of both calls stays as it is, with the raw download link for an agent that fetches the bytes itself.

**Two limits.**

- A file has no page when the server cannot settle its release from the path alone. The design names these files. An agent can still fetch them as today.
- `download_files` still has to read the whole file within 50 seconds. A file that needs longer gets no link from this call. Its refusal says only that the file is unavailable, so the download guide names this limit.

## Capabilities

### New Capabilities

- `saved-file-page`: the page, its address, the two ways in, the browser session, what the page shows, and how an agent gets the link.

### Modified Capabilities

- `audio-moments`: the audio excerpt is for the agent. The person gets the page link.
- `disclosure-evidence`: one opening on the page leaves one receipt, and a seek leaves none.

## Impact

- Code: `server_transfer.py`, `session_oauth.py`, `auth_sessions.py`, `artifact_recovery.py`, `upload_tokens.py`, `commands.py`, `image_view.py` and `public_tools.py`. The access checks do not change.
- One static page file. No new dependency, table or setting.
- `download_files` gains three optional arguments, so clients that cache the tool list need a refresh.
- Docs: the download guide, the deployment guide, the tool reference, and the shipped skill with its media skill.
- Evermatter Cloud keeps its signed-in download link in this change.

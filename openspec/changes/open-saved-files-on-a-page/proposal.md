## Why

An agent quotes a moment in a saved recording, video, image or PDF and wants to show it. Today `download_files` gives a raw download link that dies within minutes. On a phone, a person gets a file to save instead of the moment to hear or see. A claim should lead to its source in one tap, and the address in a note should still work next year.

## What Changes

- **A page for one saved file.** A personal server serves `/open/<page id>`. The page plays or shows the file at the quoted moment, shows the time range and offers the download.
- **A lasting address.** The address holds the stable id of the memory page and the moment. It never holds a path, a title or a file name.
- **Two ways in.** The first click works without a sign-in, through a grant that lives 15 minutes. After that, the same address asks for the owner's sign-in once and remembers that browser.
- **A browser session that can only view.** Every other route refuses it. The owner can end it from the page or from the command line.
- **The existing call gives the link.** `download_files` takes a moment: `start_sec` and `end_sec`, or `pdf_page`. Its reply tells the agent to give the person this link, with the moment. There is no new tool.
- **Large files stay cheap.** The page streams the original with seeking. Seeking no longer makes the server read the whole file again.

The raw download link stays in the reply for an agent that fetches the bytes itself.

## Capabilities

### New Capabilities

- `saved-file-page`: the page, its address, the two ways in, the browser session, what the page shows, and how an agent gets the link.

## Impact

- Code: `server_transfer.py` (the routes), `session_oauth.py` (a second use of the owner sign-in), `auth_sessions.py` (a second audience), `artifact_recovery.py` and `upload_tokens.py` (the page grant and one digest for each file version), `document_identity.py` (its PDF reader also draws a page), `commands.py` and `public_tools.py` (`download_files`).
- One static page file. No new dependency, table or setting.
- `download_files` gains three optional arguments, so clients that cache the tool list need a refresh.
- Docs: the download guide, the deployment guide, the tool reference and the shipped skill.
- Evermatter Cloud keeps its signed-in download link in this change. `design.md` says what Cloud needs so that the address and the call stay the same.

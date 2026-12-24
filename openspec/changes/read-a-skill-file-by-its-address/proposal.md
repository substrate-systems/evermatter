## Why

A skill result tells the agent to read the skill's supporting files with the client's resource tool. Some agents have no such tool: background helpers, and clients that list no resources. A `skill://` address given to `read_page` is taken for a page title, so the read is refused or waits for the title index.

## What Changes

- `read_page` and `read_memory` take `skill://<name>/<path>` for a file of a skill, and `skill://<name>` for its page. The reply is the one the file's vault path gives.
- A skill is found by the caller's own view, so a restricted caller reads by the address what it reads by the path. A withheld, switched-off or unknown skill or file is one not-found, and no such address waits for page titles.
- While the skill list is being built, every address gets the same retryable answer. A list that cannot be read, or is still not ready after ten minutes, is not promised to a retry.
- A file that is no UTF-8 text stays refused, and the refusal says what to do.
- A served `SKILL.md` with folder files says that `read_page` opens them by their address.
- Writes do not take the address.

## Alternatives

- Resolve the address in `resolve_page`, which writes share. Rejected: each writer would have to be kept from it.
- Add a tool that reads skill files. Rejected: `read_page` already reads them by path, and each tool costs every client context.

## Impact

- Code: `skills_extension.py`, `commands.py`, `find.py` (one refusal site).
- The description of `read_page` does not change: the tool surface has no room left, and the line in the served `SKILL.md` says it where it is needed.
- The bytes and digest of a served `SKILL.md` with folder files change.
- The Rust read engine already hands such an address to Python.

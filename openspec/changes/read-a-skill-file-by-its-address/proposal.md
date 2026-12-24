## Why

A skill result tells the agent to read the skill's supporting files with the client's resource tool. Background helpers have no such tool. A `skill://` address given to `read_page` is taken for a page title, so the read is refused or waits for the title index.

## What Changes

- `read_page` and `read_memory` take `skill://<name>/<path>` for a file of a skill, and `skill://<name>` for its page. The reply is the one the file's vault path gives.
- A skill is found by the caller's own view, so a restricted caller reads by the address what it reads by the path. A withheld, switched-off or unknown skill or file is one not-found, and no such address waits for page titles.
- That not-found says that a skill added or changed a moment ago can be missing for a short time, and that `skill://<name>` lists a skill's files. The list of skills can be behind the vault, and no state is checked, so a withheld skill reads no differently.
- While the skill list is being built, every address gets the same retryable answer. A list that cannot be read is not promised to a retry: the refusal says to search for the skill's name.
- A file that is no UTF-8 text stays refused, and the refusal says what to do.
- A served `SKILL.md` with folder files says that `read_page` opens them by their address.
- Writes do not take the address.

## Alternatives

- Name the folder's vault path in the served `SKILL.md` instead. Rejected: an agent already holds the address and tries it on `read_page`.
- Resolve the address in `resolve_page`, which writes share. Rejected: each writer would have to be kept from it.
- Add a tool that reads skill files. Rejected: `read_page` already reads them by path, and each tool costs every client context.

## Impact

- Code: `skills_extension.py`, `commands.py`, `find.py` (one refusal site).
- The description of `read_page` does not change: the tool surface has no room left, and the line in the served `SKILL.md` says it where it is needed.
- The bytes and digest of a served `SKILL.md` with folder files change.
- The Rust read engine already hands such an address to Python.

# Take an upload call with one clear meaning

## Why

An assistant that sends several files with one description, or names a place and no lane, makes a call with one clear meaning. `upload_files` refused it, and the files waited for another try. Other calls name a place that their lane cannot take. Their refusal did not say which field was missing.

## What Changes

- One `description` beside several `uploads` goes to each file that has none of its own. The reply says for how many files it counts.
- A `scope` and a `category` with no lane mean lane `evidence`. The reply says so.
- A place that the lane cannot take is refused in one sentence that names the missing field, or the fields to leave out and the lane that takes them.
- The tool's text says that evidence takes both fields and source takes neither.

## Not in this change

- One `title` or `domain` beside several files. A title names one file, so one title would give different files the same name. An upload has no field for either, also with one file.
- One `filename`, `size_bytes`, `expected_sha256` or `import_identity` beside several files. Each belongs to one file.

## Impact

- `public_tools.py`, `openai_tools.py`, `public_surface.py`, `commands.op_transfer_artifact` and `upload_handoff.prepare_batch`.
- No ticket, stored file or send changes its form. A call that worked before gets the same answer.

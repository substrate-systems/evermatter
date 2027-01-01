## Why

A person who exports their Cloud memory gets every page, but a picture or PDF that lies in shared storage is named after its checksum, such as `_Originals/sha256/3d/3df7….blob`. The page names the file as `Sources/Articles/form.pdf`, and nothing in the archive has that name. So a person who leaves cannot open their own files, and a note app shows a broken link. An original that lies in the media store already goes out at its own path.

## What Changes

- The Cloud export writes an original from shared storage at the path that its page names, once for each live page that files it.
- The object also stays under its checksum when any other file in the archive still refers to it, such as a page in Trash. Nothing is left out.
- The format marker of shared storage stays in the archive, so a restore builds the same kind of archive as today.

Other exports, backups and cell moves keep the storage names.

Two repairs ride along. The documented restore accepts an export of a vault whose root is the managed root. The operator export leaves out unfinished uploads, as the other exports do.

## Capabilities

### Modified Capabilities

- `hosted-vault-portability`: a Cloud export gives shared originals their own file names.

## Impact

A new module `export_names.py`, the writer of the planned archive and the scaffold check in `vault_portability.py`, the file list of `cloud_operator_portability.py`, the export tests and `docs/deployment.md`. The pause reports a larger planned size, and copies and plans the same files. Stored data, the API and the screens do not change. An archive can grow when several pages file the same bytes.

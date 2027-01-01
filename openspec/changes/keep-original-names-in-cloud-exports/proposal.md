## Why

A person who exports their Cloud memory gets every page, but a picture or PDF that lies in shared storage is named after its checksum, such as `_Originals/sha256/3d/3df7….blob`. The page names the file as `Sources/Articles/form.pdf`, and nothing in the archive has that name. So a person who leaves cannot open their own files, and a note app shows a broken link. An original that lies in the media store already goes out at its own path.

## What Changes

- The Cloud export writes an original from shared storage at the path that its page names, once for each page that files it.
- An object of shared storage that the export cannot place this way stays in the archive under its checksum, so nothing is left out.
- The format marker of shared storage stays in the archive, so a restore builds the same kind of archive as today.

Exports through `export_quiesced_vault`, backups and cell moves stay as they are.

## Capabilities

### Modified Capabilities

- `hosted-vault-portability`: a Cloud export gives shared originals their own file names.

## Impact

`cloud_export_steps.py` (pause and pack), the export tests and `docs/deployment.md`. No stored data, no API and no screen changes. An archive can grow when several pages file the same bytes.

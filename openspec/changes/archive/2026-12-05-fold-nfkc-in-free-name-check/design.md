# Design

## Decision

The free-name check keys a name by `vault_name_key(name, form="NFKC")`, in one helper (`vault.free_name_key`) that the disk listing, the store listing, the claimed prior names and the rename's own-name test all use.
A candidate and every taken name fold to the same key, so a name that NFKC folds onto a taken one counts as taken and takes the collision number.

Read, edit, and file delete fold the filename to NFKC within the requested folder and require exactly one on-disk match.
Two names with one NFKC form in a folder make the path answer `AMBIGUOUS_PATH` for both notes.
The check exists to stop that state, so it keys on the form the doors use.

## Layout and listing integration

The folder allocator reads the store's child names and applies the same NFKC key to each. For binaries, the allocator includes disk entries that the store may still be importing. A root vault uses its bracketed suffix when a title name collides.

A listing keeps entries that it can read and reports a partial result for permitted entries whose reads failed. An unrestricted owner in an empty-policy vault can see these names after a check for tombstones. A governed listing reports an omission without its name when the path policy permits the notice but the read cannot prove disclosure.

A name that gains a path separator under NFKC would point to a different file. Read and edit ask the caller to rename it on disk. A listing reports this spelling among its skipped entries if the caller may see it. Overview warns when it omits such entries from the owner's counts.

## Left as it is

The check on a live page's title (`title_occupancy.TitleCheck.held`) keeps its NFC key.
A bare link resolves by a title's NFC key, and the resolver's title map is NFC-keyed throughout the index.
A new stem is NFKC-stable, so a typed title that differs from it only by a compatibility character cannot resolve to it through its stem, and there is no link to take over.
Changing that key would change an index-wide identity for no case that this change reaches.

Existing files are not renamed.
A folder that already holds two such names stays ambiguous until one is moved; this change prevents a new one.

## Effects on existing pages

The NFKC file-name rule also reaches pages that already exist.
Name drift plans each title-named page's name with the same rule, so it now offers renames for names that hold full-width brackets, `…`, half-width katakana or Korean compatibility jamo.
It only offers: nothing renames without the owner's yes.
The fold turns Korean compatibility jamo into conjoining jamo (`ㅋㅋㅋ` becomes `ᄏᄏᄏ`), which look alike but are different characters; the title keeps what was typed.
The new filename uses the same NFKC form as a note lookup.

A note with such a name reads, edits, takes observations, lists, and moves to Trash under its exact identity. Trash previews, placement, and receipts use the same path. A rename within the existing folder folds the destination filename and keeps the folder's spelling.

## Alternatives not taken

Refusing the second save, or merging it into the first, was not taken: a save of an existing title already gets a numbered name, and the same rule covers this case.

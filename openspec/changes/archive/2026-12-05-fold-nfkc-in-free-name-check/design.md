# Design

## Decision

The free-name check keys a name by `vault_name_key(name, form="NFKC")`, in one helper (`vault.free_name_key`) that the disk listing, the store listing, the claimed prior names and the rename's own-name test all use.
A candidate and every taken name fold to the same key, so a name that NFKC folds onto a taken one counts as taken and takes the collision number.

Why NFKC and not the vault's NFC key: every door opens a path through its NFKC spelling and requires exactly one on-disk name with that spelling.
Two names with one NFKC form in a folder make the path answer `AMBIGUOUS_PATH` for both notes.
The check exists to stop that state, so it keys on the form the doors use.

## Layout and listing integration

The folder allocator reads the store's child names and applies the same NFKC key to each. For binaries, the allocator includes disk entries that the store may still be importing. A root vault uses its bracketed suffix when a title name collides.

A listing keeps entries that it can read and reports a partial result for visible entries whose reads failed. An unrestricted owner in an empty-policy vault can see these names after a check for tombstones. A governed listing releases the names before it counts the failures.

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
The fold is not changed here, because NFKC is the form every door opens a path by.

A note with such a name reads, edits, takes observations and lists.
Append, delete and replace still refuse it, as before; this change does not reach them.

## Alternatives not taken

Refusing the second save, or merging it into the first, was not taken: a save of an existing title already gets a numbered name, and the same rule covers this case.

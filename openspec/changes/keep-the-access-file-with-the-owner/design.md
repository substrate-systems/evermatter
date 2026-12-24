## Context

The rules of `_access.yaml` hold only while the file at that place is the one that the owner wrote. A restricted writer must not change it, replace it, take it away or put something in its empty place. The reviews of this change found the same kind of fault several times: a path that the rule did not recognise, though it led to the file. Each repair added one more spelling. This design names the whole question instead.

## Decisions

### D1. One question, asked in one function

`access.holds_access_rules(root, path)` answers whether a path reaches the place of the access file. No other code compares a caller's path with the file's name to protect it.

Two kinds of caller ask it:

- **The write doors**, through `connector_boundary._is_policy_storage`. It stands beside the policy tree and the activation manifest, in the admission of a target and in the last check before the write. A folder that comes back from the trash asks for each file and folder inside it (`connector_boundary.require_no_rules`), because its own admission names the folder alone. It is the only folder that a restricted writer can put in place whole.
- **The jobs that treat a page as the companion of an original**: `originals.bound_companion`, the paired file of a move, the inventory of the conversion, and both loops of `evicted_members`. A page names its original freely, so these jobs would otherwise move, replace or export the access file on behalf of the page's author. They run as the owner, so the write doors do not stop them.

The list of jobs comes from a search for every place that opens, moves, replaces or exports a file because a page names it. Each such place asks `bound_companion` or the rule itself, or it accepts only files that cannot be the access file: a Markdown page, a file in the page's own source folder, a file in the storage folder of a collection, or a name that Evermatter makes.

### D2. The disk answers when the file is there

A file can have names that its text does not show: a short name on Windows, a link, another case. When the access file and the path both exist, the disk says whether they are one file (`Path.samefile`). A list of spellings is never complete there, and it does not have to be.

A page that the store serves is not looked for on the disk, because a request reads it from the store alone. Such a path ends in `.md`, and no other name that a disk gives the access file does. The owner can still link the access file to such a page, which D4 covers.

### D3. An empty place is a folder and a name

In a vault without an access file, the disk has no file to compare. A folder in the empty place closes every page, and a file there sets rules.

- **The folder** usually exists, so the disk says whether it is the managed folder. The text is compared as well, for a folder that is not there and for a disk that reads names more loosely.
- **The name** is compared by its ASCII letters and digits only, after compatibility forms and case are folded and a Windows stream is cut off. Disks ignore different characters: dots and spaces at the end, format characters, variation selectors. A list of them is never complete. Here none of them counts, so there is no list.

A short name of the file needs no rule here. It exists only once the file does, and then D2 holds. A short name of the managed folder is a question about a folder, so the disk answers it.

### D4. A link leads to a second place

The access file can be a link. What is in the target's place is read as the rules, whether it is there already or fills the place later. So D3 is asked for that place too, with the target's folder and name.

A link that leads to itself has no such place. The rule then protects only the link.

### D5. Every step of the path counts

D3 looks at each step of the path. A path through the place is refused, also when a later `..` leads out again, because creating a folder makes each folder on the way.

## What a wrong answer costs

- **A wrong yes** refuses a restricted writer a path, or treats a page as having no original. It takes a file or a folder with the same letters as the access file in the managed folder, such as `access.yaml`, or a path in such a folder. Such a name has no other use there, and the owner can still write any path. While the access file is a link, the same holds for the target's name in its folder. A target name without Latin letters then covers more names.
- **A wrong no** opens the pages that the owner closed. So the text comparison is meant to be broader than any disk.

For most paths the rule reads three file records at most: the path, the access file, and the access file's own entry. It reads the path's own record only when the store does not serve it, and it follows a link only when the access file is one.

## Proof

- `tests/test_confined_writers.py` asks the rule for each kind of spelling, creates files and folders at and through the empty place and the missing target of a link, and gives the file a second name on the disk. It also checks that a page of the store is not looked for on the disk, which `tests/test_vault_store_read_surface.py` proves for every read of a store vault. It runs the check of the originals and the conversion with a page that names the file.
- `tests/test_recover_access_rules.py` restores a folder over the missing target of a link, in a vault of files and in a store vault.
- `tests/test_media_store.py` covers both loops of the export.
- `tests/test_windows_path_alias_guard.py` asks a real NTFS disk for the short names of the file and of the managed folder. The native Windows job runs it.
- These parts of the rule were taken out one at a time, and a test failed each time: each step, the disk's answer for the file, the comparison by letters, the folder, both ways to compare the folder, the place that a link leads to, and the question whether the store serves the path.

## Limits

- The question and the write are two steps. Most write doors ask again right before the write, and the check of the originals reads the page's binding again under the vault guard before it replaces a file. Creating a folder and deleting a file ask once. A program outside the vault's writers can change the disk in between, and it could change the file without them.
- A restricted writer cannot create links. A link that the owner makes from another folder to the access file is recognised by D2 while the file exists.
- A path with `..` is refused by the file layer before a file is opened. The rule resolves it only so that its answer does not depend on that.

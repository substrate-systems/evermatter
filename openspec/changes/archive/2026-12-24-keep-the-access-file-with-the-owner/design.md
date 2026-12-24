## Context

The rules of `_access.yaml` hold only while the file at that place is the one that the owner wrote. A restricted writer must not change it, replace it, take it away or put something in its empty place. The reviews of this change found the same kind of fault several times: a path that the rule did not recognise, though it led to the file. Each repair added one more spelling. This design names the whole question instead.

## Decisions

### D1. One question, asked in one function

`access.holds_access_rules(root, path)` answers whether a path reaches the place of the access file. No other code compares a caller's path with the file's name to protect it.

Two kinds of caller ask it:

- **The write doors**, through `connector_boundary._is_policy_storage`. It stands beside the policy tree and the activation manifest, in the admission of a target and in the last check before the write.
- **The jobs that treat a page as the companion of an original**: `originals.bound_companion`, the paired file of a move, the inventory of the conversion, and both loops of `evicted_members`. A page names its original freely, so these jobs would otherwise move, replace or export the access file on behalf of the page's author. They run as the owner, so the write doors do not stop them.

### D2. The disk answers when the file is there

A file can have names that its text does not show: a short name on Windows, a link, another case. When the access file and the path both exist, the disk says whether they are one file (`Path.samefile`). A list of spellings is never complete there, and it does not have to be.

`samefile` follows links. A link in the file's place whose target is gone has nothing to compare, so the rule compares the resolved paths in that case.

### D3. The text answers when the file is absent

In a vault without an access file, the disk has nothing to compare. A folder in the empty place closes every page, and a file there sets rules. So the name is compared as the most lenient disk reads it. The comparison folds case, compatibility forms and the backslash. It drops what a disk drops: dots and spaces at the end, a stream behind a colon, and invisible format characters.

A short name needs no text rule. It exists only once the file does, and then D2 holds.

### D4. Every step of the path counts

The rule checks each leading part of the path, with `.` and `..` resolved up to that part. A path through the file's place is refused, also when a later `..` leads out again, because creating a folder makes each folder on the way.

## What a wrong answer costs

- **A wrong yes** refuses a restricted writer a path that contains the file's name as a component, or treats a page as having no original. Such a name has no other use at the managed root. The owner can still write any path.
- **A wrong no** opens the pages that the owner closed. So the text comparison is broader than any one disk.

The rule reads at most two file records for each question, and none for an original that is not on the disk.

## Proof

- `tests/test_confined_writers.py` asks the rule for each spelling, creates files and folders at and through the empty place, and gives the file a second name on the disk. It runs the check of the originals and the conversion with a page that names the file.
- `tests/test_media_store.py` covers both loops of the export.
- `tests/test_windows_path_alias_guard.py` asks a real NTFS disk for the short name. The native Windows job runs it.
- Each part of the rule was taken out in turn, and a test failed.

## Limits

- The question and the write are two steps. The write doors ask again right before the write, and the check of the originals reads the page's binding again under the vault guard before it replaces a file. A program outside the vault's writers can still change the file between the two, and it could do so without them.
- A restricted writer cannot create links. A link that the owner makes from another folder to the access file is recognised by D2 while the file exists.

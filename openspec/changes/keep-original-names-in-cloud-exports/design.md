## Context

The pause copies each present member into staging and writes a plan. The pack reads the plan, hashes each staged copy and writes the ZIP. Shared objects are members at their storage path today. `export_compatible_vault` already writes originals at their logical paths, for a release that knows no shared storage, but the three-step Cloud export does not use it.

## Decisions

### The pack chooses the names, from the staged copies

The pack has each staged file and its real SHA-256 before it writes the manifest. It finds the names there, so the pause reads no page, holds writers no longer and keeps its plan. It reads no vault.

Alternative: plan the names in the pause. Rejected after review. The pause does not hash, it would read every page under the hold, and the walk that it would use skips Trash, the archive folder and unreadable pages. An original that only such a page files would then have left the archive.

Alternative: use `export_compatible_vault`. Rejected, because it drops the format marker, rewrites Trash metadata and refuses an export when one original is missing.

### One rule decides whether the stored object may leave

The pack searches every staged file for the checksum of each shared object. A file that holds the checksum and is a live page at its original's companion path gives that original a name. Any other file that holds the checksum keeps the object at its storage path, beside the names. One kind of page does not count: a live page that files another original and only refers to this one, as each page of a video's frames does.

So a page in Trash, a page that was moved without its original, a page that cannot be read and a record that only mentions the checksum all keep the object. The page of an original that its owner deleted keeps the object too, and gives it no name: a file at that path would count as restored. A page with the mark of a delete that holds a stored-copy reference files a live original, because a delete takes that reference off. No case needs its own rule, and an unknown case costs one extra copy instead of a lost file.

### Which names the archive takes

A name is taken when the path is inside the archive's path rules, its class is canonical, no file has it, and no folder on its way is a file or is spelled differently. The access file and the manifest are never written from an original. Otherwise the object keeps its storage path.

Only an object whose bytes match its checksum gets a name. Damaged bytes stay at the storage path, as today, and do not stop the export.

### Limits

A second name holds the bytes a second time. The Cloud gives the pack the planned size of the pause as its limit. So the pause adds the size of each shared object once more, up to the limit of an export. This raises the limit, the part size and the deadline, and writes nothing. The pack counts what each name costs in the archive: the bytes of a second copy, and the manifest record and ZIP headers of each member, which grow with the path. The same function plans the size in the pause. First each object gets what one more copy allows, which the plan always has room for: both names of two pages, or one name beside the object at its storage path. Then the objects get further names as long as they fit, the ones with the fewest copies first. A page whose name does not fit reads the object at its storage path.

The restore in the guide accepts 10 GiB by default, and the export allows more. Names never take an archive over that size when it fits without them. When the names would push the manifest over its own limit, which only a vault with tens of thousands of files can reach, the archive leaves without names. So names never make an export fail.

### Restore

The marker stays, so the restored archive uses shared storage for new files. It already reads an ordinary file beside the marker as the original, which is the state of an archive in the middle of a conversion.

## Risks

- The search reads the staged files once more. It reads in blocks and holds about one megabyte.
- A page that spells the checksum with escape signs in its header would not be found. No writer of Evermatter does that.
- An original whose name the export leaves out, such as `thumbs.db`, keeps its checksum name. So does one that is named as the archive's manifest in any case, and, in a vault whose root is the managed root, one in a folder that has the name of the wrapper folder: a later check of the archive would refuse it.
- An original that three or more pages file can have a name for only some of them. Its bytes are then in the archive under at least one name and under the checksum.
- A vault whose names would take the archive over the default limit of the restore keeps checksum names for the originals that no longer fit.

## Undo

Revert the commit. Archives with named originals stay valid, because they hold ordinary files and the marker. An archive that holds a file in a top folder called `Models`, `Secrets` or `Credentials` restores only with a release that has this change, and an older release refuses it as a whole. A release up to 0.267.0 also refuses the whole archive when one named original has a name that such a release keeps for itself, such as `talk.key` or a folder `Models` at any depth. Before, that original left under its checksum, which those releases accept. The refusal names the cause and changes nothing, and `docs/deployment.md` lists the names.

An older release that had bound a vault whose root is the managed root could write external state at the top of an archive. This release refuses such an archive. The set-up of a Cloud cell creates the wrapper folder, so the export of such a cell holds no such file.

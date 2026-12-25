## Why

A stdio server or a command runs in whatever folder its caller is in. What a name means must not depend on that folder: a model name means the hub model or its cached snapshot, and a program name means the program on `PATH`.

## What Changes

- Every lane whose library would read a model name as a local path asks one helper first. A name that also exists in the working directory is refused before the library is called, and the refusal names the remedies: start the process from another folder or, in a lane that also loads folders and only for a folder of the operator's own, give the setting the folder's full path.
- An absolute path, and a name written as a relative path, stays the operator's own choice.
- A refusal is the state "model unavailable" that each lane already has.
- A cached snapshot that is handed over as a path keeps the trust of a hub model: it is not loaded as a path when it names module classes of its own.
- The speaker sidecar loads its pipeline in its own folder, because a pipeline names further hub models. The voice model needs a speechbrain that keeps a hub model's files in the hub cache.
- The pinned `uv` of a checkout is used by the package that runs from that checkout, or when `EVERMATTER_UV` names it, as `upgrade.sh` does. On Windows, from Python 3.12, program lookup leaves out the working directory.

## Alternatives

- Hand over the snapshot folder in place of the name in every lane. Rejected: a first load has no snapshot, and the check that keeps a hub model's trust covers one library only.
- Refuse paths too. Rejected: a path in a setting is the operator's explicit choice and the way to load a model of their own.
- A setting that switches the check off. Rejected: a full path already says that a folder is meant, and a hub-only lane has no use for it.
- Change the working directory of the server. Rejected: relative paths in the operator's settings would change their meaning.

## Impact

- Code: `model_cache.py`, `program_lookup.py`, the model lanes, the diarizer sidecar, `service_upgrade.py` and the client hooks.
- A model name that never exists in the working directory loads as before.

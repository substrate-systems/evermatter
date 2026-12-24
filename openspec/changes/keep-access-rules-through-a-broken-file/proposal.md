## Why

`_access.yaml` lets an owner hide folders from their assistant (`excluded`) or protect them from writes (`readonly`). Two kinds of file look right to their author and hide nothing, and no one is told:

- An entry that starts with the managed folder's name, such as `Knowledge Base/Diary`. The shipped guide says that this name is ignored.
- A file with a slip in it: YAML that does not parse, one folder name in place of a list, a list with no tier above it, or a folder name that YAML reads as a number or as true or false.

The second kind also opens folders that were hidden a moment before, because a slip while editing replaces the good rules with none.

## What Changes

- An entry means the same with and without the managed folder's name in front, in any letter case.
- One name in place of a list is a list of one. A name is read as text, whatever type YAML gives it.
- A file that cannot be read or understood leaves the last good rules in force. A copy of the last good file in the vault's private state folder carries them over a restart.
- With no good rules kept, a file that is not understood has no effect, as today. A file that cannot be opened hides every page, as today.
- While the file is not the rules in force, each result that the owner's assistant gets has an `access_warning` that names the fault and what applies, and `evermatter doctor` fails with the same text. The text quotes nothing from the file. Another caller gets no such field.
- `evermatter personalize` writes nothing over a file that it does not understand.

## Alternatives

- Hide every page while the file is not understood and no good rules are kept. Rejected: it removes the search rows of the whole vault, which must then be built again, and it shuts out an owner who can reach the vault only through their assistant. The warning tells that owner what is open.
- Refuse each call. Rejected for the same reason.

## Impact

- Code: `access.py`, `command_surface.py`, `doctor.py`, `personalize.py`, `relayout/disclosure.py`, `read_engine_client.py`.
- A file whose meaning changes gets a new identity, so its indexes follow the new rules. Every other file keeps its identity and its indexes.
- The Rust read engine hands a read to Python while the file cannot be used, so the reply carries the warning.
- Not covered: an unknown key such as `exclude`, and an entry that names no folder, still have no effect and no warning. Refusals carry no warning.

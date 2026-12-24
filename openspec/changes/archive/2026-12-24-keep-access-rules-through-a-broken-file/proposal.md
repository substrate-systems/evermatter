## Why

`_access.yaml` lets an owner hide folders from their assistant (`excluded`) or protect them from writes (`readonly`). Many files look right to their author and hide nothing, and no one is told:

- An entry that starts with the managed folder's name, such as `Knowledge Base/Diary`. The shipped guide says that this name is ignored.
- A file with a slip in it: YAML that does not parse, a misspelt `excluded:`, one folder name in place of a list, forgotten dashes, or a folder name that YAML reads as a number, a date, or true or false.

A slip while editing also opens the folders that were hidden a moment before, because it replaces the good rules with none.

## What Changes

- An entry means the same with and without the managed folder's name in front, in any letter case.
- One name in place of a list is a list of one, and the names in a mapping (`Diary:`) count like list entries. A name is read as text, whatever type YAML would give it.
- Everything else that the file says is a fault. While the file has a fault, a folder stays closed that either the rules in force before or a readable entry of the file closes. A copy of the last good file in the vault's private state folder carries those rules over a restart.
- With no earlier rules, the readable entries apply alone. A file that cannot be opened hides every page when no good rules are kept, as today, and a link whose target is gone counts as such a file.
- While the file has a fault or cannot be opened, each result object and each refusal that the owner's assistant gets has an `access_warning`, over MCP and REST. It names the line and what applies, and quotes nothing from the file. `evermatter doctor` fails with the same text. Another caller gets no such field.
- `evermatter personalize` writes nothing over a file from which it would lose an entry.

## Alternatives

- Hide every page while the file has a fault and no good rules are kept. Rejected: it removes the search rows of the whole vault, which must then be built again, and it shuts out an owner who can reach the vault only through their assistant.
- Refuse each call. Rejected for the same reason.

## Impact

- Code: `access.py`, `command_surface.py`, `server_rest.py`, `doctor.py`, `personalize.py`, `relayout/disclosure.py`, `read_engine_client.py`.
- A file whose meaning changes gets a new identity, so its indexes follow the new rules. Every other file keeps its identity and its indexes.
- The Rust read engine hands a read to Python while the file has a fault, so the reply carries the warning.
- A file with a key of the owner's own beside `readonly` and `excluded` now has a fault, so its owner gets the warning until the key is gone. A misspelt key looks the same.

## Limits

- A file that is absent gives no rules, also when it was deleted by accident: nothing tells that apart from a wish. The kept copy stays, so a later file with a fault is read beside the rules of the last good one.
- An entry that names no existing folder has no effect and gives no warning, because an owner may write the rule before the folder.
- An owner of a hosted vault who cannot edit files reads the warning and needs whoever imported the file to correct it.
- Two processes that serve one vault may hold different rules until the file is correct again. Neither opens a folder that it held closed, and the kept copy never gets narrower beside a fault.
- The command line shows the fault through `doctor` only.

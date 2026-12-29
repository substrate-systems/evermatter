# Give OpenAI's plugin its own tool list

## Why

OpenAI's [plugin guidelines](https://developers.openai.com/apps-sdk/app-submission-guidelines) (6.2b) want each operation that a model can call as a tool of its own, with a description, an input schema and annotations. A generic tool may not select an operation or fetch the schema of one that the directory did not review.

`inspect_memory` and `manage_memory` are such tools. Each takes an operation name and a free `arguments` object, and `read_instructions` hands out the schema. They exist because a list with every operation is too long for a client to read. That reason still holds for every other client.

## What Changes

- On Evermatter Cloud, a login that comes from ChatGPT or Codex gets a list of its own, on the address that the plugin has now. It holds today's typed tools and 28 more, so that every request that a person makes in a conversation has a tool, and not the two doors. The server refuses a call to a door from such a login.
- The server tells these logins apart by the OAuth client id that the gateway signs. Every other app and every personal server keep today's list, also when a request carries no proof. So does the retired address, which an older public listing uses.
- `read_instructions` explains only the tools that the caller's list holds.
- The tool texts of the short list follow OpenAI's rules on restricted data: no payment card, credential or government identity number, no picture that shows one, and health records only when the person asks.
- The listing and the notes to the reviewer say openly how the list is chosen.
- The package for OpenAI's directory and the Codex package with hooks name no door. Their texts are rewritten at one point in the build, and the build stops when a door or an unlisted operation is left.
- `cancel_uploads` is marked destructive for every client, because it discards bytes that are waiting. `memory_settings` is marked destructive too, because it replaces a setting.

## Not in this change

- No operation is removed from another client.
- `edit_note`, `decide_review_item` and `transfer_memory` stay as they are. Each has one subject, a published set of actions and typed fields.
- What a person cannot do from ChatGPT or Codex on Cloud at first: define a page type or a relation of their own, install a pack, move one line from a note to another, fold two copies of a kept file into one, decide file by file what an import takes in, and fetch from or send to a connected service. Another client does it. The last one waits for a change of the gateway, which signs those calls by the name of the door. These get tools in a later update: OpenAI reads a changed list from the server each day and publishes it after automated checks.
- Names for faces. Cloud switches them on for each server, and the list has to be the same on all.
- Upkeep of the store: audits, bulk repair, changes of identity, export of a store and the steps that belong to a program. They stay with the other clients.

## Impact

- The public tool table, the list and call paths of the server, the OpenAI branch of the package build, and every text that names a door.
- People who connected ChatGPT or Codex to Cloud by hand get the short list too.
- Home tells a person to paste import instructions into ChatGPT. That sentence has to name another app before the release.
- No change to the gateway, the web sign-in, stored data, governance or the save path.

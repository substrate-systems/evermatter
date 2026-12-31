# Give OpenAI's plugin its own tool list

## Why

OpenAI's [plugin guidelines](https://developers.openai.com/apps-sdk/app-submission-guidelines) (6.2b) want each operation that a model can call as a tool of its own, with a description, an input schema and annotations. A generic tool may not select an operation or fetch the schema of one that the directory did not review.

`inspect_memory` and `manage_memory` are such tools. Each takes an operation name and a free `arguments` object, and `read_instructions` hands out the schema. They exist because a list with every operation is too long for a client to read. That reason still holds for every other client.

## What Changes

- On Evermatter Cloud, a login that comes from ChatGPT or Codex gets a list of its own, on the address that the plugin has now. It holds today's typed tools and 25 more, so that nearly all requests that a person makes in a conversation have a tool, and not the two doors. The main things that are left out stand below, and the public documentation lists all of them (task 4.4). Some of the added tools cover one subject with a fixed, published choice, such as to pause or resume a sharing rule. That keeps the list short enough for an app to choose from and for Codex to show. A reviewer who reads 6.2b strictly could refuse such a tool, and its choices then become tools of their own. The server refuses a call to a door from such a login.
- The server tells these logins apart by the OAuth client id that the gateway signs. Every other app keeps the full list of its server, also when a request carries no proof. So does the retired address, which an older public listing uses. The full list of Cloud loses the operations for faces. In the full list of every server, `memory_settings` gets another mark (below). Nothing else changes there.
- `read_instructions` explains only the tools that the caller's list holds.
- The tool texts of the short list follow OpenAI's rules on restricted data: no payment card, credential or government identity number, no picture that shows one, and health records only when the person asks.
- The listing and the notes to the reviewer say openly how the list is chosen.
- The package for OpenAI's directory and the Codex package with hooks name no door. Their texts are rewritten at one point in the build, and the build stops when a door or an unlisted operation is left.
- The operations for faces leave the list of Evermatter Cloud for every client. A Cloud server recognises people in pictures only when the operator names that server in a setting, and the list has to be the same on all. The setting names no server by default. The field `people` of `search_memory` leaves the short list for the same reason. The full list keeps it, because all servers share that schema, and a server that does not recognise people refuses such a search. A personal server keeps all of it.
- `memory_settings` is marked destructive for every client, also on a personal server, because it can replace a setting. `cancel_uploads` has that mark already and keeps it.

## Not in this change

- No other operation is removed from another client.
- `edit_note`, `decide_review_item`, `transfer_memory` and `memory_settings` stay as they are. Each has a published set of actions and typed fields. They were made before the rule for the added tools, and they do not all keep it: the design names the differences under "Risk".
- What a person cannot do from ChatGPT or Codex on Cloud at first: define a page type or a relation of their own, install a pack, move one line from a note to another, fold two copies of a kept file into one, decide file by file what an import takes in, fetch from or send to a connected service, and see a kept picture, video or document in the conversation. Another client does it, where the server offers it: not every server of Cloud can show a kept file yet. The connected service waits for a change of the gateway, which signs those calls by the name of the door. The view of a file waits until every server of Cloud can show one. Three more are not ready for the first list: to write and confirm a new sharing rule, to give or end the standing access of an app, and to import a whole table. Rows go in with `add_records`, fifty at a time. The refusal of such a call says that this list does not offer it yet. Later updates add tools for these as far as the size of the list allows, which is about one more tool of average size today. So an update first joins or shortens tools, or waits until the versions of Codex in use find a tool that does not fit by a search. Until then another client does it. OpenAI reads a changed list from the server each day and publishes it after automated checks.
- Upkeep of the store: audits, bulk repair, changes of identity, export of a store and the steps that belong to a program. They stay with the other clients.

## Impact

- The public tool table, the list and call paths of the server, the OpenAI branch of the package build, and every text that names a door.
- People who connected ChatGPT or Codex to Cloud by hand get the short list too.
- Home tells a person to paste import instructions into ChatGPT. That sentence has to name another app before the release.
- No change to the gateway, the web sign-in, stored data, governance or the save path.

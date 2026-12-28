# Give OpenAI's plugin its own tool list

## Why

OpenAI's [plugin guidelines](https://developers.openai.com/apps-sdk/app-submission-guidelines) (6.2b) want each operation that a model can call as a tool of its own, with a description, an input schema and annotations. A generic tool may not select an operation or fetch the schema of one that the directory did not review.

`inspect_memory` and `manage_memory` are such tools. Each takes an operation name and a free `arguments` object, and `read_instructions` hands out the schema. They exist because a list with every operation is too long for a client to read. That reason still holds for every other client.

## What Changes

- Evermatter Cloud serves OpenAI's listed plugin on an address of its own. The list there holds today's typed tools and eight more, and not the two doors. The gateway and the server both refuse a call to a door on that address.
- Every other address, every personal server and every connection that a person makes by hand keep today's list, also when a request cannot prove its address.
- `read_instructions` on that address explains only the tools that the list holds.
- The tool texts on that address follow OpenAI's rules on restricted data: no government identity number and no picture that shows one, and health records only when the person asks.
- The package for OpenAI's directory names no door. Its skills are rewritten at one point in the build, and the build stops when a door or an unlisted operation is left.
- `cancel_uploads` is marked destructive for every client, because it discards bytes that are waiting.

## Not in this change

- No operation is removed from another client.
- `edit_note`, `decide_review_item` and `transfer_memory` stay as they are. Each has one subject, a published set of actions and typed fields.
- More tools. After the listing is public, OpenAI reads a changed list from the server each day and publishes it after automated checks. A tool that people miss is added then, one at a time.
- What a person of the listed plugin cannot do there: moves, imports, dataset queries, sharing rules, face controls, schema work, packs, bulk repair and pictures shown in the chat. Home, or another client, does it.

## Impact

- The public tool table, the list and call paths of the server, the Cloud address check, the OpenAI branch of the package build, and every text that names a door.
- The Cloud gateway and the web sign-in need one new host, with a rule that binds a token to its host.
- No change to stored data, governance or the save path.

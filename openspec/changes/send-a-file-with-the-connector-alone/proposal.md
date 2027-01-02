# Send a file with the connector alone

## Why

An assistant that has the connector and no installed skill does not reliably keep a picture or a long file from a disk. The reply of an upload names the upload block of the skill, which that client does not have, and tells it not to look for another way to send. The server takes the file from any client that makes the right request. Some assistants guess the request, and the server's refusals correct them. Others stop, and the file is not kept.

The design of `return-upload-values-not-commands` left this open, in its question whether `files` and `page` are enough for a client with no skill.

## What Changes

- `read_instructions(topic='uploads.request')` describes the request that an upload ticket takes: its method, its authorization header, its form fields and its answers. An assistant that can send a file from the disk in a web request of its own then need not guess. The text describes an interface. It holds no command, no script and no value of a ticket.
- The send step of each reply whose files go in one request each names that topic for a client with no skill. That holds for one file and for several files in one call.
- The step after it addresses only an app that can send neither with the skill nor by itself.
- The answer to the topic `upload-block` names the new topic for a client with no skill.

## Not in this change

- A client that cannot make such a request, for example one that can only search or read pages. `name-a-way-on-without-the-skill` names the person's Home page or a page link for it.
- A file above the limit of one request, and the import lane. They still need the skill's block, and the topic says so.
- The listed Claude edition. Its skill has no upload block and never opens an upload. Nothing here tells an assistant that has a skill to send a file by itself.

## Impact

- `upload_handoff.py`, `public_surface.help_for`, and the step texts and the `upload-block` answer in `file_routes.py`.
- The active change `name-a-way-on-without-the-skill` says in its own delta which app its step addresses, and which topics `read_instructions` still refuses. Both sentences are made exact here, so that the two deltas agree in either archive order.
- No change to a ticket, to what a ticket admits, to the send page or to how a file is saved. The description holds on Exomem Cloud too, whose upload address takes the same request.

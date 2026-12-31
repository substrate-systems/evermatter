# Send a file with the connector alone

## Why

An assistant that has the connector and no installed skill cannot keep a picture or a long file from a disk. The reply of an upload names the upload block of the skill, which that client does not have, and says that such a file needs the plugin. The server can take the file; nothing tells the client how to send it.

The design of `return-upload-values-not-commands` left this open, in its question whether `files` and `page` are enough for a client with no skill.

## What Changes

- `read_instructions(topic='uploads.request')` describes the request that an upload ticket takes: its method, its authorization header, its form fields and its answers. An assistant that can reach the web can then send the file itself. The text describes an interface. It holds no command, no script and no value of a ticket.
- The send step of every ticket for one file in one request names that topic for a client with no skill. For a held Source it still names the way for a short text first.

## Not in this change

- A client with no way to the web, which needs the person to open a page. The page today serves an Evidence ticket that names its destination. Its extension is a change of its own, and `design.md` says what that change must settle.
- A file above the limit of one request, several files in one call and the import lane. They still need the skill's block. The text says so for a large file and an import, and says to send several files one by one.

## Impact

- `upload_handoff.py` and `public_surface.help_for`.
- No change to a ticket, to what a ticket admits, to the send page or to how a file is saved. The description holds on Exomem Cloud too, whose upload address takes the same request.

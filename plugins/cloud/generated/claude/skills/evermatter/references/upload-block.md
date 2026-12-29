# Upload block

This plugin has no upload block and no other uploader, and it runs no command. Read this when a file has no file
handle, or when a server reply or a tool description names the upload block.

## Keep a file

A payment card number, a card security code, a PIN, a password, a login code or a live key stays out until the person asks to keep it.
Then keep it, and say in your answer that every app signed in to this memory as its owner can read it.
This plugin cannot take a kept file back. When the person wants a code hidden, keep a copy with it covered, or save the
facts alone.

Take the first route that fits the file.

1. **Text**, such as a text file or a report that you wrote. Put the whole text in the call, word for word:
   - For material to reason from, call `save_source` with `title`, `source_kind` and `content`. A Source page keeps the
     words, not the file.
   - For proof or a finished report, call `save_evidence` with `scope`, `category`, `text` and `name`. Evermatter keeps a
     text file with that name.

   Evermatter takes payment card numbers and some long keys out of the text, and the reply says so. It does not find every
   secret, and it keeps a short password as written. When you cannot send the text whole, take route 3.
2. **A file that the client gave you a handle for.** Call `save_source` or `save_evidence` with the handle in `files`,
   up to eight in one call. On Evermatter Cloud, `upload_files` takes no handle.
3. **Every other file**: a binary file with no handle, a file on a disk, or text that is too long for a call. You
   cannot send it. The person adds it on their Evermatter Home page, as the next section says.

Never pass `upload={path}`, and never call `upload_files`. Both only open an upload for an uploader that this plugin
does not have. Never encode a file as text to get round this.

## Give the person the Home link

1. Say plainly that the file is not kept yet, and that this plugin cannot send it.
2. Call `observe_transfer(action="import_handoff")`. In `routes`, take the `home_url` of the entry whose `kind` is
   `browser`. Skip the `cli` entry: it needs a program that this plugin does not ship.
3. Give the person that link. It opens their signed-in Home page, where they choose "Add files" and pick the file. The
   button can also read "Add".
4. When they say that they added it, follow [importing](importing.md) from step 2 of its flow. Say that the file is
   kept only when the filing reads `done`. The page keeps each file as a Source, also when it is proof.

If the call fails, say that the file is not kept, and that the person can add it on their Evermatter Home page.

## A reply that carries `send` values

A reply with `send` values means that an upload was opened and nothing was kept.

1. Do not say that the file is saved.
2. Do not use the values, show them or write an uploader for them.
3. Keep the file by a route of "Keep a file" above.
4. Leave the open upload alone. It ends by itself. `cancel_uploads` releases only a file that already arrived.

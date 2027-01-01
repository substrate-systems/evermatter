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
   cannot send it, but the person can, by a link as the next section says.

Never pass `upload={path}`, and never call `upload_files`. Both open an upload for an uploader that this plugin does
not have. Never encode a file as text to get round this.

## Give the person a link

1. Make the link now, in the same turn: a link that you only offer keeps nothing. Call `save_source` or
   `save_evidence` with an empty `upload`, written `upload={}`, and the save's usual arguments.
2. In the same answer, give the person the reply's `page` link and say that the file is not kept yet. They open it on
   the device that has the file, and pick the file there. The link takes one file, and it works for a limited time.
3. When the person says that the file is sent, do the reply's `status` step. The file is kept only when that step
   reads `saved`. When its answer holds `next`, do that step too.
4. When the person wants the link to stop working and no file came by it, call
   `cancel_uploads(uploads=["<the reply's status name>"])`.

When the reply holds no `page`, no upload was opened. Then, and for a file that the link's page finds too large, give
the person the Home link.

## Give the person the Home link

1. Say plainly that the file is not kept yet, and that this plugin cannot send it.
2. Take the `home_url` of the save's reply. Without one, call `observe_transfer(action="import_handoff")`. In
   `routes`, take the `home_url` of the entry whose `kind` is `browser`. Skip the `cli` entry: it needs a program that
   this plugin does not ship.
3. Give the person that link. It opens their
   signed-in Home page, where they choose "Add files", or "Add", and pick the file.
4. When they say that they added it, follow [importing](importing.md) from step 2 of its flow. Say that the file is
   kept only when the filing reads `done`. The page keeps each file as a Source, also when it is proof.

If the call fails, say that the file is not kept, and that the person can add it on their Evermatter Home page.

## A reply that carries `send` values

A reply with `send` values means that an upload was opened for an uploader, and nothing was kept.

1. Do not say that the file is saved.
2. Do not use the values, show them or write an uploader for them.
3. When the reply also holds a `page` link, give the person that one and make no second call. Else keep the file by a
   route of "Keep a file" above, and leave the open upload alone: it ends by itself.

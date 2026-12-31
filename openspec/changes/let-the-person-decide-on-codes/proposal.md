# Let the person decide on codes

## Why

The shipped texts tell an agent never to send a file that shows a card code, and they do not say what to do instead. They have no rule for a gift voucher, whose code is a part of the thing: what it is, who gave it and its last day are worth keeping, and a reminder needs them.

The texts also refuse for the person. The memory is theirs. They may want a password or a payment card in it, and no text lets them have it.

## What Changes

- A gift voucher, a ticket or a booking is kept whole by default, its code included. In the same turn the agent saves what it is, who gave it, its value and its last day, and adds a dated plan item. It repeats the code only when the person asks for it.
- A password, a secret key, a payment card or a login code stays out by default. When the person asks to keep a file that shows one, the agent keeps the file and says in one line who can read it. It does not refuse and does not ask again. In ChatGPT it keeps none, because OpenAI's rules for apps forbid it, and it says so. The same holds in Codex for the plugin from OpenAI's directory.
- A person who wants a code hidden says so before the save. A client that can edit a picture then keeps a copy with the code covered; every other client saves the facts without the file. The server covers nothing, and no tool takes a kept file back. A class alone hides nothing: governance decides who reads a page.
- A client that holds no file to send, such as an app that shows the model a picture and passes on no file, saves the facts and says that the picture was not kept.

## Not in this change

The server takes a card number and a long labelled key out of the text that it keeps beside a file. That stays, also when the person asked to keep the file. The file's own bytes are never changed, and the text that the server itself reads out of a picture is not cut: the number of a kept card can stand on its page, where search finds it. A card number or a long labelled key that the person types is taken out or refused in the same way, also when they ask to keep it. A later change gives the person's request a path through that step.

Nothing here lets a person remove a kept file through an assistant: Sources and Evidence are append-only. That needs a change of its own.

## Impact

- `save_source` and `save_evidence` descriptions, the engagement and page-type references, the capture workflow, the learning instruction, the file routes of the directory edition, and the picture text of the prompt hook.
- No change to storage, to governance or to any reply.

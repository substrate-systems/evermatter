# Keep a typed secret when the person asks

## Why

`let-the-person-decide-on-codes` lets a person keep a picture or a file that shows a password, a secret key or a payment card. The same request with typed text still fails: the server cuts a card number, a key and a long labelled password out of the text before it saves it. The reply says so, but the person asked for the opposite, and the memory is theirs.

## What Changes

- `save_source` takes `keep_secret` in `options`, for its typed `content`. An agent sets it only when the person asked to keep that secret. The save then keeps the text whole. An agent that tries another tool, or whose text was cut, is told which call keeps it.
- The page is marked. The reply names what was kept, such as one card number, and says that every app signed in to this memory as its owner can read it.
- The owner reads the text back whole with `read_page`. Every other command leads to the page by its title and shows none of its text. So does a read by a caller with restricted access.
- A client that names itself as ChatGPT can neither save with the option nor read the secret. OpenAI's rules for apps forbid it there. Codex with the plugin from OpenAI's directory keeps and corrects none either, for the same rules, and it can read one.

Without the option nothing changes: the server cuts the same values as today.

## Not in this change

- `save_evidence`, notes, observations, records and session recaps keep today's rule. So do titles, captions, reasons, tags and file names, also in a call with the option.
- A short password, a PIN and a security code have no shape that the server knows, and are kept today when an agent sends them. The default for them stays the agent's judgement. With the option they get the same marked page.
- Removing one kept page from Evermatter Cloud, which nothing does yet, needs its own change.

## Impact

- The text cut of `save_source`, the reply filter for one kind of page, every command that returns text of such a page, corrections and the duplicate check of Sources, and one clause in the tool texts.
- `release-gate` gains one narrow exception. The review covers it as a change to credentials. `get-payload-shape`, `durable-source-capture` and `agent-prominence-control` name theirs.
- A user note.

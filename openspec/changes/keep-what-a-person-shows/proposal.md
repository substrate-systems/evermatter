## Why

A person tells an assistant things by showing them: a chat with a friend that holds a username, a photo of a label, a screenshot of an agreement. The assistant uses what it sees for the task and then drops it.

- **Contact details are not named as lasting facts.** The per-turn rule names the people a person knows, but not how to reach them. An assistant uses a handle once and does not save it, so the person has to find it again.
- **A pasted picture can be lost.** The client keeps it in a temporary folder. Nothing reminds the assistant to keep the file.
- **A kept picture can still say too little.** The text read out of a picture does not say who is in it, why the person showed it, or what was agreed.

The decision is what counts as said by the person, and where a reminder about a picture belongs. The hook, the served rules and the skill must agree on it.

## What Changes

- **Shown counts as said.** The capture rule covers what the person says or shows, also when it stands only in a picture.
- **How to reach a known person is a lasting fact.** A username, number or address goes on that person's page. Names of strangers do not.
- **A shared picture is kept with its meaning.** The assistant keeps the exact bytes, as Evidence when the picture is proof and else as a Source. When a later session needs it, the assistant also saves who is in it, when, why the person showed it, what was decided or promised and what followed, linked to the picture, the people and the work.
- **A reminder only for a prompt with a pasted picture.** The prompt hook of Claude Code or Codex adds one text to such a prompt, in each of its modes, also when the picture is the whole prompt. At the levels `off` and `light` it adds none. While it knows no level it adds the text, which asks only for what capture allows. Other prompts do not carry it.
- **In Claude Code, sending a file can take one command.** The hook that reads a tool's result can set up the upload script and give the finished command. It does so only for a save through the tools of the server that its install names. For an upload address on another computer, the client must also say that the server comes from configuration that the person owns. That address must then use HTTPS and lie on the host that this configuration names. A connector of the person's account gets no command there, because the client stores no address for it. The answer to a sent picture then names its meaning as the next step.

Out of scope: the exact bytes of a pasted text. Its meaning is saved, as for anything that the person says. Also out of scope: keeping the file for a client that cannot hand it over or cannot run the send. There the assistant saves the meaning and says that the picture itself was not kept. Keeping the file through the connector alone, without the plugin's hooks, is not delivered yet and belongs to the next change.

## Impact

- Spec: `agent-bootstrap-contract`.
- Code: the prompt hook, the tool-result hook, the answer to a finished upload, the served capture rules, the skill texts and the generated plugin copies.

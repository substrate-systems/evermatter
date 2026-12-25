## Context

The capture rule reaches an assistant in three places: the skill, the rules that a recall serves, and one sentence that the prompt hook sends on each turn. The sentence is the only one that survives a compaction. Its size counts on every turn.

Claude Code and Codex mark a pasted picture in the prompt text as `[Image #N]`. Claude Code also tells the assistant the path of the file. The mark is part of the client's own format, so a hook can read it without judging what the person wrote.

## Decisions

1. **Contact details join the per-turn sentence.** The sentence already names the people the person knows. A few words more cost less than a second reminder, and the case has no other sign that a hook could see.
2. **The picture text is conditional.** It is sent only with a prompt that carries the mark. In the per-turn sentence it would cost every turn. In the skill alone it would be read once and lost after a compaction.
3. **The hook asks at the prompt, not at the end of the turn.** The assistant looks at the picture while it answers, so the meaning is fresh then. A check at the end would hold a finished answer back.
4. **Bytes and meaning are two duties.** The bytes are kept in any case, unless the picture shows a secret, because the temporary copy can disappear. The meaning is saved only when a later session needs it, so a joke picture gets no note.
5. **The assistant judges strangers and jokes.** The rule names the classes. No word list decides them.
6. **`light` stays silent.** It captures only on request.
7. **The answer to the upload asks for the meaning.** A send takes several calls. An assistant that has read the prompt's text can end the task when the file is kept, so the server repeats the second duty at that point, with the finished link. The server knows the kind of file from the page's name.
8. **The hook prepares the send.** Without it, an assistant loads the skill, reads a reference and sets up a script before it can send one file, and it often ends its turn first. The tool-result hook runs on the same computer, holds the same reference and sees both the path and the ticket. The assistant still runs the command, so the client's own shell policy decides. A hook that sent the file itself would go around that policy.

A picture that is named by its path, or that another client sends without the mark, gets no conditional text. The rule still covers it.

## Proof

Real assistants run the same cases with the old and the new texts, with the hooks and through the connector alone. The cases are a username that stands only in a picture, a number said in passing, a pasted chat without a word beside it, a pasted chat with one line, a joke picture and a forum thread by strangers. The texts ship when each positive case is right in at least five of six runs and more often than with the old texts, and neither control writes anything it should not.

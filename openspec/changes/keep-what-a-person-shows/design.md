## Context

The capture rule reaches an assistant in three places: the skill, the rules that a recall serves, and one sentence that the prompt hook sends on each turn. The sentence is the only one that survives a compaction. Its size counts on every turn.

Claude Code and Codex mark a pasted picture in the prompt text as `[Image #N]`. The mark is part of the client's own format, so a hook can read it without judging what the person wrote. Claude Code also tells the assistant the path of the file. This change relies on a path from no other client.

## Decisions

1. **Contact details join the per-turn sentence.** The sentence already names the people the person knows. A few words more cost less than a second reminder, and the case has no other sign that a hook could see.
2. **The picture text is conditional.** It is sent only with a prompt that carries the mark. In the per-turn sentence it would cost every turn. In the skill alone it would be read once and lost after a compaction.
3. **The hook asks at the prompt, not at the end of the turn.** The assistant looks at the picture while it answers, so the meaning is fresh then. A check at the end would hold a finished answer back.
4. **Bytes and meaning are two duties.** The hook asks for the bytes of every pasted picture, unless it shows a secret, because the temporary copy can disappear. The meaning is saved only when a later session needs it. So the file of a joke picture may be kept, with the Source page that every kept file has, but the picture gets no note and no other page.
5. **The assistant judges strangers and jokes.** The rule names the classes. No word list decides them.
6. **`light` stays silent.** It captures only on request.
7. **The answer to the upload asks for the meaning.** A send takes several calls. An assistant that has read the prompt's text can end the task when the file is kept, so the server repeats the second duty at that point, with the finished link. The server knows the kind of file from the page's name.
8. **The hook prepares the send.** Without it, an assistant loads the skill, reads a reference and sets up a script before it can send one file, and it often ends its turn first. The tool-result hook runs on the same computer, holds the same reference and sees both the path and the ticket. The assistant still runs the command, so the client's own shell policy decides. A hook that sent the file itself would go around that policy.
9. **The command only sends to the person's own server.** A tool result is text from a server, and any server can choose a name that looks like Evermatter's. The hook therefore acts only on the two saves that can wait for a file, over the connection that it belongs to. The upload address must be on that connection's host or on this computer. The host comes from the plugin's own server file or option, or from the entry that Claude Code uses for the server: the project's private one, else the nearest shared `.mcp.json` in the project or a folder above it, else the user's. A repository can therefore not point the server elsewhere and still get the user's entry compared. Claude Code uses a shared entry only after approval, and the hook does not read the approval, so an entry that waits for it can also cost the command. For a connection on this computer it comes from the base URL that the installer of the service wrote down. The client does not store the address of a claude.ai connector, so the plugin for such a connector gives the command only for an address on this computer. When nothing names the host, the hook adds nothing, and the assistant follows the skill as before.
10. **A client that cannot send still saves the meaning.** The answer to a picture's save names the upload block in the skill. A client without the skill or a shell cannot take that step, so the answer names a second one: save what the picture means, and tell the person that the picture itself was not kept.
11. **A person without a page needs no new rule.** What the picture says about a person goes on their entity page when it resolves to one. Otherwise the assistant saves one short compiled observation, as the capture rule already says.

The prompt hook sends the same text to Claude Code and Codex, and the text asks for an upload with the path. For an assistant that has no path, the text says to save only what the picture means and to say that the picture was not kept.

A picture that is named by its path, or that another client sends without the mark, gets no conditional text. The rule still covers it.

## Proof

Real assistants run the same cases with the old and the new texts, with the hooks and through the connector alone. The cases are a username that stands only in a picture, a number said in passing, a pasted chat without a word beside it, a pasted chat with one line, a joke picture and a forum thread by strangers. The bar was at least five of six right runs for each positive case, and more than with the old texts. A control fails on a note, or on a page other than the Source page of the kept file. A kept file alone is no failure. The runs with the hooks meet the bar's share, with fewer runs than planned; `tasks.md` gives the result. It also says what the connector alone does not deliver yet.

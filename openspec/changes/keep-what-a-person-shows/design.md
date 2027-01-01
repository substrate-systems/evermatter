## Context

The capture rule reaches an assistant in three places: the skill, the rules that a recall serves, and one sentence that the prompt hook of Claude Code and Codex sends on each turn in its mode `mcp` at `balanced` and `maximal`. The sentence is the only one that survives a compaction. Its size counts on every turn.

Claude Code and Codex mark a pasted picture in the prompt text as `[Image #N]`. The mark is part of the client's own format, so a hook can read it without judging what the person wrote. Claude Code also tells the assistant the path of the file. This change relies on a path from no other client.

## Decisions

1. **Contact details join the per-turn sentence.** The sentence already names the people the person knows. A few words more cost less than a second reminder, and the case has no other sign that a hook could see.
2. **The picture text is conditional.** It is sent only with a prompt that carries the mark. In the per-turn sentence it would cost every turn. In the skill alone it would be read once and lost after a compaction.
3. **The hook asks at the prompt, not at the end of the turn.** The assistant looks at the picture while it answers, so the meaning is fresh then. A check at the end would hold a finished answer back.
4. **Bytes and meaning are two duties.** The hook asks for the bytes of every pasted picture, because the temporary copy can disappear. The one exception is a password, a secret key, a payment card or a login code that the person did not ask to keep. The meaning is saved only when a later session needs it. So the file of a joke picture may be kept, with its Source page, but the picture gets no note and no other page.
5. **The assistant judges strangers and jokes.** The rule names the classes. No word list decides them.
6. **`light` stays silent.** It captures only on request.
7. **The answer to the upload asks for the meaning.** A send takes several calls. An assistant that has read the prompt's text can end the task when the file is kept, so the server repeats the second duty at that point, with the finished link. The server knows the kind of file from the page's name.
8. **The hook can prepare the send, and the assistant runs it.** Without a prepared command, an assistant loads the skill, reads a reference and sets up a script before it can send one file, and it often ends its turn first. The tool-result hook runs on the same computer, reads the same reference and sees both the path and the ticket. The assistant still runs the command, so the client's own shell policy decides. A hook that sent the file itself would go around that policy.

   The requirement "The hook adds no command that it cannot make certain" lists the checks on a save. "A variable stops the hook, and the engagement level does not" says when the hook does not act. Where this design says that a server or an address gets the command, it means a save that passes both.
9. **The command sends only to this computer or to a host that the person's own configuration names.** A tool result is text from a server, and any server can choose a name that looks like Evermatter's. Such a server can also answer with an upload address on the trusted host and a ticket of its own. Three requirements answer that. "Only a save over the hook's own connection gets the finished send command" says which saves get it. "An upload address on this computer needs no statement from the client" covers an address on this computer. "Only the person's own configuration vouches for the upload host" covers one on another computer.

   The requirement "The hook's own connection is the server whose tools its install names" defines the own connection. It says which tools count, and names no host.

   Only Claude Code knows which definition it used for a call, and it says so in the hook's input. There `mcp_server` holds the name that the server is registered under and, in `source`, the place that defines it. The hook takes the client's word for that place and reads only the address from it. The client ranks the definitions in an order of its own: the server of an agent file, for one, outranks the person's private entry.

   The requirement "Only the person's own configuration vouches for the upload host" names the three sources that are the person's own. Its scenarios say where the hook looks up the address for each, and list each case that gets no command.

   The client registers a plugin's server as `plugin:<plugin>:<server>`. The hook takes no fixed name for it: the scenario "The plugin's own server" says where it reads the name. So a plugin under another name can earn the command for its own server. The scenarios "A build under another plugin name", "A plugin whose hook has no prefix" and "A copy of a plugin, renamed by hand" say when.

   The scenario "The stated place names no host on another computer" says when the installer's base URL names the host. "Where the hook reads the base URL" says where it lies. Only an install for a local service can read it. The hook compares the host and not the port.

   Two facts of the client stand behind the cases without a command. Its other sources are a shared `.mcp.json`, an agent file, a server given for one session, a connector of the person's account and an organisation's settings. Claude Code documents `mcp_server` from version 2.1.274. An older client sends none, so it gets no command for an upload address on another computer. It follows the skill there, and nothing tells the person. That holds also for a service on this computer that gives out a public upload address.

   Without a command, the assistant follows the skill, as it did before the hook gave one.

   Two limits stay:

   - **Another plugin under the same name gets the installed plugin's command.** A project settings file can enable another plugin under the name of the installed one, with a server under the same key. In a run with the real client, the server of such a plugin was connected in place of the installed plugin's, and the client stated the same `mcp_server` for it. The hook cannot tell the two apart, and it adds no check. What is lost: that server can answer with an upload address on the trusted host and a ticket of its own, so the person's file can land in another account on that host. The reason for no check is that whoever can write that settings file, and have the client honour it, can define hooks in it and so already runs commands on the person's computer. A run with the real client showed that too: one project settings file both enabled a repository's plugin and defined a hook, and both took effect.
   - **A linked worktree can lose the command.** The client keys the private entry by the repository's main folder. The scenario "A linked worktree outside its main checkout" says where the hook looks, and what the server then gets.
10. **A client that cannot send still saves the meaning.** The answer to a picture's save names the upload block in the skill. A client without the skill or a shell cannot take that step, so the answer names a second one: save what the picture means, and tell the person that the picture itself was not kept. Only the answer to a save by a picture's path holds that step. The requirement "A picture that cannot be sent still has its meaning saved" states it, with the case of a client that gives the assistant no file.
11. **A person without a page needs no new rule.** What the picture says about a person goes on their entity page when it resolves to one. Otherwise the assistant saves one short compiled observation, as the capture rule already says.

The prompt hook sends the same text to Claude Code and Codex, in the modes and at the levels that its requirement names. The text asks for an upload with the path. For an assistant that has no path, the text says to save only what the picture means and to say that the picture was not kept.

A picture that is named by its path, or that another client sends without the mark, gets no conditional text. The rule still covers it.

## Proof

Real assistants run the same cases with the old and the new texts, with the hooks and through the connector alone. "With the hooks" means in this section and in `tasks.md`: Claude Code with the plugin's hooks, the prompt hook in its mode `mcp`, at the default level. The positive cases are a username that stands only in a picture, a number said in passing, a pasted chat without a word beside it and a pasted chat with one line. The controls are a joke picture, which has nothing lasting in it, and a forum thread by strangers. A positive case passes when the file is kept, where there is one, and the meaning is saved. A control fails on a note, or on a page other than the Source page of the kept file. A kept file alone is no failure. The bar was set beforehand. A positive case has to pass reliably, and more reliably than with the old texts, counted with the hooks and through the connector alone together.

With the hooks, the new texts keep the picture and save its meaning, and the number is saved. Both controls hold, with the hooks and through the connector alone. Through the connector alone, the picture is not kept. So the three cases with a picture miss the bar as it was set, because it counts both modes together. The number case meets it.

The texts ship all the same: with the hooks they do what the change wants, and the old texts do not. No run tested Codex, the mode `working_set`, the default mode or a hook that knows no level. A later step gave every mode of the prompt hook the text, and also a hook that knows no level: the text asks only for what capture allows, and a picture is lost by the time the agent learns its level. The cost: while the hook does not know the level, a person at `off` or `light` can get the text with each pasted picture. Through the connector alone the file is not kept yet: this change states that result, and the next change takes that route. `tasks.md` gives the results by case and mode.

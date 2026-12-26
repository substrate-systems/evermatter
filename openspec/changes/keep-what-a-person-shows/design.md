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
9. **The command only sends to the person's own server.** A tool result is text from a server, and any server can choose a name that looks like Evermatter's. Such a server can also answer with an upload address on the trusted host and a ticket of its own. So the hook acts only on the two saves that can wait for a file, and only over its own connection. For an upload address on another computer, the client must also say that the server comes from configuration that the person owns.

   The hook's own connection is the server whose tools its install names, and these texts use the term in that sense only. A build can give the hook the prefix of the tools of its plugin's server, and then the whole tool name must match. The build of the Cloud plugin does that. So does the build of the plugin that a self-hosted server serves under a name that it makes from its host. A hook without a prefix takes a server registered as `evermatter` or `exomem`, alone or in a plugin of either name. The plugin without a server, for an account that already connects Evermatter, also takes a connector of the person's account under that name. The own connection says which tools count. It names no host: the next paragraphs do that.

   Only Claude Code knows which definition it used for a call, and it says so in the hook's input. There `mcp_server` holds the name that the server is registered under and, in `source`, the place that defines it. The hook takes the client's word and searches no file. The client ranks the definitions in an order of its own: the server of an agent file, for one, outranks the person's private entry.

   Three sources are the person's own, and each has one place for the address:

   - `user`: the person's entry for all projects, under the registered name.
   - `local`: the person's private entry under that name, for the project's folder or a folder above it, the nearest first. The client keys this entry by the repository's main folder.
   - `plugin`: the server that the hook's own plugin defines under the registered name. The plugin's address option fills the placeholder in that definition.

   The client registers a plugin's server as `plugin:<plugin>:<server>`. The hook builds that name from the manifest and the server definitions that lie beside it in its plugin, not from a fixed name. A plugin under another name therefore earns the command in two cases. In the first, its build gave the hook the prefix of the tools under that name, as the build of a self-hosted server does. In the second, the plugin is named `exomem`, the product's earlier name, and its hook has no prefix. Outside these two cases, a copy that a person renames by hand gets no command. The client names the tools of the copy's server after the new name, and the hook has the old prefix or none, so the call is not over its own connection.

   For an entry without an address or with one on this computer, the base URL that the installer of the service wrote down names the host. Only an install for a local service can read that base URL. The upload address must be on the named host, over HTTPS, or on this computer. An address on this computer gets the command whatever the source is, also from an input that states none, because that send carries the file to no other computer.

   In each of these cases the hook gives no command for an address on another computer:

   - The source is another one: a shared `.mcp.json`, an agent file, a server given for one session, a connector of the person's account, an organisation's settings, or a value that the hook does not know. The client stores no address for a connector, so the hook has no host to compare with. That holds also where a connector is the hook's own connection, as in the plugin without a server.
   - The input holds no `mcp_server`, or no text in `source`. Claude Code documents the field from version 2.1.274. An older client sends none, so it gets no command for a server on another computer and follows the skill there, and nothing tells the person.
   - The source is `user` or `local`, and the hook finds no entry there.
   - The source is `plugin`, and the registered name is not one that the hook's own plugin gives a server. That holds for a plugin of another name. It holds for every plugin when the hook is the installer's, which has no manifest.
   - The address has no host that the hook can read, such as one with a variable, or the file that holds it cannot be read.

   The assistant then follows the skill, as it did before the hook gave a command.

   Two limits stay:

   - **Another plugin under the same name gets the command.** A project settings file can enable another plugin under the name of the installed one. In a run with the real client, the server of such a plugin was connected in place of the installed plugin's, and the client stated the same `mcp_server` for it. The hook cannot tell the two apart, and it adds no check. What is lost: that server can answer with an upload address on the trusted host and a ticket of its own, so the person's file can land in another account on that host. The reason for no check is that whoever can write that settings file, and have the client honour it, can define hooks in it and so already runs commands on the person's computer. A run with the real client showed that too: one project settings file both enabled a repository's plugin and defined a hook, and both took effect.
   - **A linked worktree can lose the command.** In a linked Git worktree that is not below its main checkout, the hook finds no private entry.
10. **A client that cannot send still saves the meaning.** The answer to a picture's save names the upload block in the skill. A client without the skill or a shell cannot take that step, so the answer names a second one: save what the picture means, and tell the person that the picture itself was not kept. Only the answer to a save by a picture's path holds that step. The requirement "A picture that cannot be sent still has its meaning saved" states it, with the case of a client that gives the assistant no file.
11. **A person without a page needs no new rule.** What the picture says about a person goes on their entity page when it resolves to one. Otherwise the assistant saves one short compiled observation, as the capture rule already says.

The prompt hook sends the same text to Claude Code and Codex, and the text asks for an upload with the path. For an assistant that has no path, the text says to save only what the picture means and to say that the picture was not kept.

A picture that is named by its path, or that another client sends without the mark, gets no conditional text. The rule still covers it.

## Proof

Real assistants run the same cases with the old and the new texts, with the hooks and through the connector alone. The positive cases are a username that stands only in a picture, a number said in passing, a pasted chat without a word beside it and a pasted chat with one line. The controls are a joke picture, which has nothing lasting in it, and a forum thread by strangers. The bar was at least five of six right runs for each positive case, and more than with the old texts. A control fails on a note, or on a page other than the Source page of the kept file. A kept file alone is no failure. The runs of the three positive cases with a picture meet the bar's share with the hooks, with fewer runs than planned. Both controls stayed without a note in every run. `tasks.md` gives these results and says where the fourth positive case falls short of the bar. It also says what the connector alone does not deliver yet.

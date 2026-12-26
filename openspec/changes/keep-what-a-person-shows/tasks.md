## 1. Rule

- [x] 1.1 The per-turn sentence, the served rules, the skill, its engagement reference and the capture workflow name what the person shows, how to reach a known person, and a picture's meaning.

## 2. Reminder

- [x] 2.1 The prompt hook adds the picture text to a prompt with a pasted picture at `balanced` and `maximal`, once, also when the picture is the whole prompt.
- [x] 2.2 The generated plugin copies carry the new texts.
- [x] 2.3 The answer to a sent picture names its meaning as the next step, with the link.
- [x] 2.4 The tool-result hook of Claude Code sets up the upload block and gives the finished send command.
- [x] 2.5 That command comes only for the two saves over the hook's own connection, and only for an address on this computer or on the host that the person's own configuration names for the server.
- [x] 2.6 The answer to a picture's save says what a client that cannot send the file does.

## 3. Proof

- [x] 3.1 Real assistants ran the cases, several runs for each case. Three positive cases have a picture: a username that stands only in a picture, a pasted chat without a word beside it and a pasted chat with one line. With the hooks, every run of these three kept the file and saved the meaning; the old texts mostly did neither. The fourth positive case, a number said in passing, has no file to keep. With the hooks its runs saved the number, but not every run passed the judge: in the run that it failed, the number stood on the right page. By the judge's count this case does not meet the bar's share, and this change claims nothing for it. Both controls, the picture with nothing lasting in it and the thread by strangers, stayed without a note in every run: with the old and the new texts, with the hooks and through the connector alone. The runs of the three cases with a picture prove that the finished command sends the picture. The unit test does not: nothing listens at its address, so it shows only that the block is set up and starts. The runs were made before 2.5. Unit tests show that a save over the hook's own connection still gets the command after it. After the hook began to take the client's statement of a server's source, runs with the real client showed which servers get the command. The person's `user` entry, the person's `local` entry and the plugin's own server still get it. An agent file's server and a plugin under another name get none. No run with a real assistant was repeated after that change; 3.3 repeats one.
- [ ] 3.2 A picture pasted into an interactive client is kept by its exact bytes, and its meaning is saved.
- [ ] 3.3 One positive case is repeated with a real assistant and the hooks after the hook began to take the client's statement of a server's source: the file is kept and its meaning saved.

Not delivered yet: through the connector alone, without hooks, the file is not kept. The next change covers that route.

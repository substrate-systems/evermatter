## 1. Rule

- [x] 1.1 The per-turn sentence, the served rules, the skill, its engagement reference and the capture workflow name what the person shows, how to reach a known person, and a picture's meaning.

## 2. Reminder

- [x] 2.1 The prompt hook adds the picture text to a prompt with a pasted picture at `balanced` and `maximal`, once, also when the picture is the whole prompt.
- [x] 2.2 The generated plugin copies carry the new texts.
- [x] 2.3 The answer to a sent picture names its meaning as the next step, with the link.
- [x] 2.4 The tool-result hook of Claude Code can set up the upload block and give the finished send command.
- [x] 2.5 That command comes only for the two saves over the hook's own connection, and only when the hook can make it certain. The address must be on this computer or, over HTTPS, on the host that the person's own configuration names for the server.
- [x] 2.6 The answer to a picture's save says what a client that cannot send the file does.

## 3. Proof

- [x] 3.1 Real assistants ran the cases, several runs for each case, with the old and the new texts, with the hooks and through the connector alone. A positive case passes when the file is kept, where there is one, and the meaning is saved. A control fails on a note, or on a page other than the Source page of the kept file. Three positive cases have a picture: a username that stands only in a picture, a pasted chat without a word beside it and a pasted chat with one line. The fourth, a number said in passing, has no file to keep. The controls are the picture with nothing lasting in it and the thread by strangers.
  - With the new texts and the hooks, every run of the three cases with a picture kept the file and saved the meaning. The number case passed in all runs but one. In that one the number stood on the right page, and the judge failed it. Both controls passed in every run: no note, and no page other than the Source page of a kept file.
  - With the new texts through the connector alone, no run of a case with a picture kept the file. The meaning was saved in every run of the pasted chat with one line. It was saved in a minority of the runs of the pasted chat without a word, and in no run of the username case. There the assistant made no call and said that it could not see the picture. So in this test that case does not reach Evermatter without the hooks. The number was saved in every run. Both controls saved nothing in every run.
  - With the old texts, the positive cases mostly failed, and both controls passed.
  - The design sets the bar, which counts the runs of both modes together. The number case meets it. The three cases with a picture miss the bar as it was set. They meet its share only with the hooks.
  - The runs of the three cases with a picture prove that the finished command sends the picture. The unit test does not: nothing listens at its address, so it shows only that the block is set up and starts.
  - The runs were made before 2.5. Unit tests show what a save over the hook's own connection gets after it. It gets the command for an address on this computer, and for an HTTPS address on the host that the person's own configuration names. It gets none for another address.
  - The hook then began to take the client's statement of a server's source. After that, runs with the real client showed which servers get the command for an address on another computer. The person's `user` entry, the person's `local` entry and the plugin's own server still get it. An agent file's server gets none there. From the hook of the installed plugin, the server of a repository's plugin named `exomem` gets none there either. Nor does a plugin's server from the installer's hook. For an address on this computer, each of these three still gets the command, where the save is over the hook's own connection. The requirement on such an address states that. A plugin under another name gets the command for its own server when its build gave the hook the prefix of its tools. The address must be one that 2.5 allows. A unit test holds that. No run with a real assistant was repeated after that change; 3.3 repeats one.
- [ ] 3.2 A picture pasted into an interactive client is kept by its exact bytes, and its meaning is saved.
- [ ] 3.3 One positive case is repeated with a real assistant and the hooks after the hook began to take the client's statement of a server's source: the file is kept and its meaning saved.

Not delivered yet: through the connector alone, without hooks, the file is not kept. The next change covers that route.

## 1. Rule

- [x] 1.1 The per-turn sentence, the served rules, the skill, its engagement reference and the capture workflow name what the person shows, how to reach a known person, and a picture's meaning.

## 2. Reminder

- [x] 2.1 In the modes `mcp` and `working_set`, the prompt hook of Claude Code and Codex adds the picture text to a prompt with a pasted picture while the level that it knows is `balanced` or `maximal`, once, also when the picture is the whole prompt.
- [x] 2.2 The generated plugin copies carry the new texts.
- [x] 2.3 The answer to a picture that is sent for a `save_source` or `save_evidence` call names its meaning as the next step, with the link.
- [x] 2.4 The tool-result hook of Claude Code can set up the upload block and give the finished send command.
- [x] 2.5 That command comes only as the requirements of the spec delta on the send command state, from "The hook's own connection is the server whose tools its install names" to "Only the person's own configuration vouches for the upload host".
- [x] 2.6 The answer to a picture's save says what a client that cannot send the file does.

## 3. Proof

- [x] 3.1 Real assistants ran the cases, several runs for each case, with the old and the new texts, with the hooks (as the design's section on proof defines it) and through the connector alone. A positive case passes when the file is kept, where there is one, and the meaning is saved. A control fails on a note, or on a page other than the Source page of the kept file. Three positive cases have a picture: a username that stands only in a picture, a pasted chat without a word beside it and a pasted chat with one line. The fourth, a number said in passing, has no file to keep. The controls are the picture with nothing lasting in it and the thread by strangers.
  - With the new texts and the hooks, every run of the three cases with a picture kept the file and saved the meaning. The number case passed in all runs but one. In that one the number stood on the right page, and the judge failed it. Both controls passed in every run: no note, and no page other than the Source page of a kept file.
  - With the new texts through the connector alone, no run of a case with a picture kept the file. The meaning was saved in every run of the pasted chat with one line. It was saved in a minority of the runs of the pasted chat without a word, and in no run of the username case. There the assistant made no call and said that it could not see the picture. So in this test that case does not reach Evermatter without the hooks. The number was saved in every run. Both controls saved nothing in every run.
  - With the old texts and the hooks, no positive case passed in more than a minority of the runs. Both controls passed in every run.
  - With the old texts through the connector alone, no run of a case with a picture kept the file either. The number was saved in every run. Both controls passed in every run.
  - The design sets the bar, which counts the runs of both modes together. The number case meets it. With the old texts and the hooks it passed in a minority of the runs. That keeps the old texts below the new ones over both modes. The three cases with a picture miss the bar as it was set. They meet its share only with the hooks, and the design says why the texts ship all the same.
  - The runs of the three cases with a picture prove that the finished command sends the picture. The unit test does not: nothing listens at its address, so it shows only that the block is set up and starts.
  - The runs were made before 2.5. What a save gets after it rests on unit tests of the requirements named there, not on these runs.
  - The hook then began to take the client's statement of a server's source. After that, runs with the real client showed which servers get the command for an address on another computer. The person's `user` entry, the person's `local` entry and the plugin's own server still get it. An agent file's server gets none there. From the hook of the installed plugin, the server of a repository's plugin named `exomem` gets none there either. Nor does a plugin's server from the installer's hook. A unit test holds the scenario "A build under another plugin name". No run with a real assistant was repeated after that change; 3.3 repeats one.
- [ ] 3.2 A picture pasted into an interactive client is kept by its exact bytes, and its meaning is saved.
- [x] 3.3 One positive case is repeated with a real assistant and the hooks after the hook began to take the client's statement of a server's source: the file is kept and its meaning saved.
  - In a first repeat the prompt named the picture without its folder, and one run did not find the file. In a second repeat the prompt gave the full path, as the client does, and every run kept the file and saved its meaning.
- [x] 3.4 After the prompt hook began to send proof to Evidence, the case with a picture of proof passes in Claude Code with the hooks. It checks that the file is kept as Evidence and not as a Source. The recorded calls also show that the meaning is saved.

Not delivered yet:

- Through the connector alone, without hooks, the file is not kept. The next change covers that route.
- In the prompt hook's default mode, which the plugin in `plugins/claude-code` runs, a pasted picture gets no text. That needs a change of the requirement "Recall Injection Defaults Off".
- While a Cloud plugin's hook knows no level, a pasted picture gets no text.
- The answer to a picture that is sent for `upload_files` names no next step.

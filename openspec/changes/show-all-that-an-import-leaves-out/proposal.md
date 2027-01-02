## Why

A person who imports a large folder asks which files were left out, and gets the first 100 with the word that there are more. The rest cannot be read. In the same way a long caption, a long chat title and a very long mail lose their end, and nothing says where the rest is. A limit is there to stop a runaway reply. It must not hide what answers the question.

## What Changes

- The list of files that an import left out can be read to its end, in pages, with the call that shows the first page. The reply names that call.
- A photo keeps the whole caption that its sidecar holds.
- A chat or note whose title is too long for a page title keeps the whole title on its page.
- A mail or note whose markup is longer than one parse reads is read in further pieces. Where one piece cannot be read, or the text is longer than an import reads, the page keeps its title and says where the whole text is.
- A table with more than 64 columns keeps them all: an import takes as many as a collection holds, and a file with more is offered a further collection for the rest. A newer export refreshes all of them.
- A preview, a sum check and a job's status go on after the last path, group or rejected row that they listed.
- A large row of a run's status comes whole, alone on its page. One above 64 KiB names the fields that it cuts.
- A message about many files names a file that lists all of them.
- A note's link and the names of attachments are whole.
- A picture that shows more readings than one reply lists says how to see the others.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `adoption-studio`: a finished stage's list of left-out members has further pages.
- `app-export-import`: a caption, a title and a long body are kept whole.
- `records`: an import maps as many fields as a collection holds, and a shortened reply goes on.
- `cloud-vault-import`: a message about many files leads to all of them.
- `media-readings`: a view that leaves readings out says how to see them.

## Impact

`import_filing`, `adoption_run`, the collection importer and its drafts, `cloud_import_windows`, the status calls of both tool lists, the readers of app exports and sidecars, `html_text` and `media_readings`. No stored record changes its meaning, and a record that an earlier release wrote still reads. An import request can be 256 KiB long, so that it can name as many columns. A new limit stops a runaway only, and the specs and `design.md` name each. `design.md` also says what an earlier release does with a wide or long saved import.

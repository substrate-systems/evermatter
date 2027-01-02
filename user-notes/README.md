# User notes

A user note tells a person who does not write code what changed. Each release's notes show on Home in Evermatter Cloud, each as a short title that opens its full sentence. After an update, the person's assistant also tells them the newest note once.

## When to add a note

Add one note when a person using Evermatter would notice your change: something new they can do, or something that now works and did not before. A change that nobody would notice needs no note.

## How to add a note

1. Create `user-notes/<short-name>.md`. People never see the file name.
2. Start the file with front matter that holds the title, between two `---` lines.
3. Write the title in plain words, on one line, at most 48 characters, with no full stop at the end.
4. Below the title, write the group that the change belongs to. See "Groups".
5. Below the front matter, write one paragraph on one line, at most 200 characters.
6. Use plain words in both. Name no module, tool, file, setting or internal term.
7. Use no Markdown in either: no bold, links, code or lists.
8. Say what the person gets, not what the code did.

Example file:

```
---
title: Batch moves and renames finish
group: save
---
Asking your assistant to move or rename a batch of pages now finishes, instead of stopping partway and repeating itself.
```

The title is about four or five words and says what the person gets. The front matter takes no key other than `title` and `group`. If the title has a colon, a `#`, or starts with a word such as Yes, On or a quote or `@`, put it in double quotes, for example `title: "Imports: faster"`. The check tells you when a title needs quotes. The assistant's one-time line after an update uses the sentence only.

## Groups

Home keeps the newest changes open and puts the rest behind one row for each group, so people can find what matters to them.

| `group` | The row on Home | Use it for |
| --- | --- | --- |
| `find` | Finding things | search, recall, the map, links between pages |
| `save` | Saving and editing | saving, correcting, moving and reviewing pages |
| `lists` | Lists and plans | collections, records, plans and their views |
| `media` | Pictures, files and recordings | photos, documents, audio, video, uploads |
| `apps` | Apps and your own server | connections, plugins, skills, running and updating your own server |
| `privacy` | Privacy and sharing | what an app or a person may see |
| `speed` | Speed and reliability | something is faster or stops less |
| `fix` | Smaller fixes | something that should have worked and now does |

Use `fix` for an ordinary repair, whatever it is about. Use another group when a person would be glad to hear of the change. A note without a group shows under "Other changes".

## When to add no note

A `feat`, `fix` or `perf` pull request must either add a note or state that it has none. For no note, put this line in the pull-request body:

```
User note: none
```

The pull-request check reads the title type, the note files the pull request adds or changes, and that line. It checks each note's shape, including the title and the group, and never judges its words or your choice of group.

## How notes reach people

1. The release build gives each note to the first release tag whose history contains the commit that added the file.
2. Each release writes its notes at the top of its `CHANGELOG.md` entry, under "What's new".
3. The same release removes the files of those notes from this folder.
4. Home keeps showing a released note: the release build reads it from the release tag.

This folder holds only notes that are not released yet.

Never reuse a file name. The check refuses a note whose file name an earlier note used, because a release would announce it again.

Never rename or move a note file. The build reads a renamed file as a new note and announces it again in the next release.

To reword a note that is not released yet, edit the file in place. An edit does not announce it again.

To fix a released note, edit its line in `CHANGELOG.md`. Home keeps the text that shipped.

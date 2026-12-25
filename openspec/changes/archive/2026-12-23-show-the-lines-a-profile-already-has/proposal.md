## Why

A profile page holds a person's goals and preferences for one domain, one line each. An assistant can add a line that says, in other words, what a line of the page already says. The preview that it must read first shows only the new line, and the save answers that it is saved. Nothing names the line that is there, so the assistant does not know, and the person has the same goal twice.

A removal has a second fault. A profile page refuses it for want of a preview, and `remove_observation` refuses to preview. The refusal sends the agent to another action.

## What Changes

- A preview that adds a line to a profile page lists the live lines that the page already has in the same category, each whole as recall serves it and with the id that `edit_note` takes. It also says how many lines of other categories stand there. Its `next_action` asks the agent to change one of them when it already says the same.
- The preview of a second profile page for a domain names the active page that the domain has, with its lines of the same categories. It refuses nothing. It also finds a page that was saved a moment ago.
- The list holds only what the caller may read. It has a bound, and the preview says how many lines it leaves out and how many it could not check.
- `remove_observation` previews and commits as the other observation actions do.

The agent judges the meaning. Evermatter compares only categories, so it computes no similarity and holds no word list.

A preview that listed every line of a long page was tried. It holds more text, and assistants then added the second line although the first one was in the list. So the preview holds one category and as few sentences as possible. Only when a category gains its first line does the preview list the other lines, because one of them may say the same. That can be a new line, a line that replaces one of another category, or a line that only changes its category. A duplicate under another category is therefore not shown while the page has a line of the same category. The preview then gives only the number of those other lines, and the assistant can read the page.

A goal that is saved in an ordinary note is not covered. No index in memory maps a domain to the lines of its profile, so the save would have to look the page up and read it while it holds the store.

A profile without topics, which is one for everything, is not covered: the preview of a second such page does not name the first. An edit that turns a page into the second profile of a domain is not covered either, because only the preview of a new page looks for the first one.

Moving or embedding a line from another page into a profile is not covered either. Its preview shows the changed lines of each page and does not list the lines that stand there.

## Capabilities

### Modified Capabilities

- `profile-curation`: a profile preview names the lines that already stand in the category of a new line, and a removal has a preview.

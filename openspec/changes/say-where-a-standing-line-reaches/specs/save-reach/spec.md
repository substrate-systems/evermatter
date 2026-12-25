# Save Reach Specification

## Purpose

Tell the assistant and the person, at the moment of a save, whether the standing lines just saved will reach every chat or only chats about their subject, and give one confirmed way to make them reach every chat.

## ADDED Requirements

### Requirement: A save says where its standing lines reach

The reply to a governed save that adds or replaces at least one line whose category or kind carries the trait `position` SHALL hold `reach` once for the whole save, in every form of the reply. A save without such a line SHALL carry none. The registry's trait SHALL decide, never a category's key or a line's words. `reach` SHALL hold `state` and `say`: a short statement of where the lines reach, which asks nothing and holds no code, reference or internal name.

#### Scenario: Two lines in one save

- **WHEN** a save adds "Never uses exclamation marks." and "Gives prices with tax." as preferences to a page about invoices
- **THEN** the reply holds one `reach` with the state `when_relevant`, and `say` quotes both lines

#### Scenario: A finding has no reach

- **WHEN** a save adds only lines whose categories do not carry `position`
- **THEN** the reply holds no `reach`

#### Scenario: A category that the vault marks

- **WHEN** the vault's own registry gives the trait `position` to the category `house style`, and a save adds a line with it
- **THEN** the reply holds `reach`

### Requirement: The statement quotes at most three lines

`say` SHALL quote at most three of the save's lines, each exactly as saved, in their order, and SHALL give the number of the others. The state, and a ready call, SHALL cover every line of the save.

#### Scenario: A save with many lines

- **WHEN** one save adds nine preferences to an ordinary page
- **THEN** `say` quotes the first three and says that there are 6 more

### Requirement: The reach has four states

`state` SHALL be the first of these that applies:

- `unknown`: the stance after the save could not be read, or does not cover the saved page yet;
- `when_relevant`: the page supplies no stance line;
- `over_bound`: the stance's own bound left out at least one of the saved lines;
- `every_turn`: the stance serves every saved line.

The server SHALL decide it from the saved page and one compile of the stance, and search no other page. A fault SHALL give `unknown` and never fail or hide the save.

#### Scenario: The stance cannot be read

- **WHEN** the save committed and the stance then cannot be compiled
- **THEN** the reply reports the save as done, and `reach` is `unknown`, and `say` says that the reach could not be checked

#### Scenario: A line without room on the global profile

- **WHEN** a line is saved on the global profile and the stance's own bound leaves it out
- **THEN** `reach` is `over_bound`, and `say` quotes the line, says that no chat gets it by itself, and names the page that takes the most room in the list for every chat

### Requirement: Only an ordinary page brings the question

`reach` SHALL carry `ask` and `call` only when the state is `when_relevant` and the saved page's fields name no project and no topic. `ask` SHALL be one line that asks whether the lines shall apply in every chat, and `call` SHALL be the ready preview that would do it. Neither SHALL come without the other. On every other page `reach` SHALL hold `state` and `say` alone. The page's fields SHALL decide, never the words of the page or its lines.

#### Scenario: The first wish in an empty store

- **WHEN** the store holds no profile, and the first save puts "Never uses exclamation marks." on a page that names no project and no topic
- **THEN** `ask` asks whether it shall apply in every chat, and `call` previews a new global profile with that line

#### Scenario: A preference on a project's page

- **WHEN** a save adds "Writes commit titles in the imperative." to a page that names the project `atlas`
- **THEN** `say` says that chats about this project get the line, and `reach` has no `ask` and no `call`

#### Scenario: A line on a subject's profile

- **WHEN** a save adds a preference to the Cooking profile, whose topic is cooking
- **THEN** `say` says that chats about cooking get the line, and `reach` has no `ask` and no `call`

### Requirement: No question comes when the list for every chat is full

When the lines of the save do not all fit the stance beside every line that it serves now, counted as the stance's own bound counts them, `reach` SHALL carry no `ask` and no `call`. `say` SHALL then say that the list for every chat is full, and SHALL name the page that takes the most room in it by its title.

#### Scenario: A full stance

- **WHEN** the lines of the page "House rules" fill the stance's bound, and a save adds a preference to an ordinary page
- **THEN** `say` says that the line reaches chats about its subject, that the list for every chat is full, and that "House rules" takes the most room in it
- **AND** `reach` has no `ask` and no `call`

#### Scenario: Only some of the lines fit

- **WHEN** a save adds three lines to an ordinary page, and the stance has room for one of them
- **THEN** `reach` has no `ask`, and `say` says that the list for every chat has no room for all of them

### Requirement: No question comes without a usable call

`reach` SHALL carry no `ask` and no `call` when the caller may not write the global profile, when a write of a global profile is pending, or when the source page holds, at the moment of the save, a sensitivity class that the global profile does not hold.

#### Scenario: A caller that may not write the profile

- **WHEN** a caller that may write ordinary pages but no profile saves a preference
- **THEN** `say` says that the line reaches chats about its subject, and `reach` has no `ask` and no `call`

#### Scenario: A page with a sensitivity class

- **WHEN** the source page holds a sensitivity class that the global profile lacks
- **THEN** `reach` has no `ask` and no `call`, so the line's text does not move to a page that is open to more readers

### Requirement: The ready call previews all lines at once

`call` SHALL be one call that this caller's surface accepts unchanged, and a preview. It SHALL hold every `position` line of the save, with its category and exact text. Without a global profile it SHALL create a page of the note type whose registry role is `profile`, with no topic. With one it SHALL change that page in place and keep every line that it holds. With several it SHALL change the one that the stance reads first. `ask` SHALL name an existing page by its title.

#### Scenario: A global profile exists

- **WHEN** the global profile holds two lines and the save added two others on an ordinary page
- **THEN** one preview call returns a page with all four lines and one proof, and `ask` names the page

#### Scenario: Two global profiles

- **WHEN** two profiles without a topic exist, and the stance reads the lines of "Working style" before those of the other
- **THEN** the call changes "Working style", `ask` names it, and the other page stays as it is

#### Scenario: The call runs as given

- **WHEN** the agent sends the call without a change
- **THEN** the preview succeeds, asks for no reason for a missing link, and writes nothing

### Requirement: The profile links its source by prose

The ready call SHALL link the global profile to the source page in one sentence of the page's text, and SHALL write no relation for it. When the page already links to the source page, the call SHALL add no second link.

#### Scenario: The source page gets a sensitivity class later

- **WHEN** the person said yes, and a month later the source page gains a line with the sensitivity class `health`
- **THEN** the global profile gains no class through the link, and each connection that got its lines still gets them

#### Scenario: The page already links there

- **WHEN** the global profile already links to the source page
- **THEN** the call adds the lines and no second link

### Requirement: The question never stops the work

The guidance that the product serves SHALL tell the agent to finish the work it was asked for, and to put `ask` as one line at the end of its answer, at most once per conversation, for all lines saved for that answer. An agent whose answer no person reads SHALL leave the question out. Nothing that the product serves SHALL ask the agent to end its turn for it, and no save SHALL wait for an answer.

#### Scenario: A save in the middle of a task

- **WHEN** the person asks for a letter and states a wish for every text, and the agent saves the wish on an ordinary page
- **THEN** the answer holds the letter, and the question stands in one line at its end

#### Scenario: A second save in the same conversation

- **WHEN** the question was put once and a later save of the conversation carries `ask` again
- **THEN** the agent does not ask again

#### Scenario: No person is present

- **WHEN** an agent works on a schedule, or for another agent, and saves a preference on an ordinary page
- **THEN** it asks nothing, the save stands, and the global profile is unchanged

### Requirement: A stated habit is not a request

The global profile SHALL change only with the proof of a preview, and only after a message of the person asks for it: a yes to the question, or the message with the habit when it already asks for every chat. When the person wants only some of the lines, the call SHALL be previewed again without the others. When the person declines or does not answer, nothing more SHALL be written.

#### Scenario: The person says yes

- **WHEN** the person answers the question with yes
- **THEN** the assistant runs the preview, commits with its proof, and the global profile gains exactly those lines

#### Scenario: The person moves on

- **WHEN** the person's next message is about something else
- **THEN** the global profile is unchanged and the lines stay on the ordinary page

#### Scenario: The person wants one of two lines

- **WHEN** the person wants "Gives prices with tax." in every chat and the other line only for invoices
- **THEN** a new preview holds that line alone, and the commit uses the new preview's proof

### Requirement: A call that has gone stale brings a fresh one

When a preview or commit of a ready call meets a global profile that was created or changed after the call was made, it SHALL write nothing. Its reply SHALL say that the page has changed, and SHALL carry one fresh preview call that adds the lines to the page as it stands now and keeps every line that the page holds.

#### Scenario: Two saves before the answer

- **WHEN** no global profile exists, two saves each carry a call that creates one, the person says yes to both, and the first is committed
- **THEN** the second call writes nothing and answers that the page has changed, with a fresh preview call
- **AND** the preview of that call holds the lines of both saves, and its commit puts them on the one global profile

#### Scenario: The page changed between preview and commit

- **WHEN** another chat adds a line to the global profile after the preview, and the agent commits with the old proof
- **THEN** the commit is refused, the other line stays, and the fresh call's preview holds it with the new lines

### Requirement: The commit quotes what every chat now gets

When the stance serves every line of a save, `say` SHALL quote the lines as saved, within its limit of three, and say that every new chat gets them. It SHALL NOT say so of a line that the stance does not serve.

#### Scenario: Two lines on the global profile

- **WHEN** the commit put two lines on the global profile and the stance serves both
- **THEN** `reach` is `every_turn` and `say` quotes both lines

#### Scenario: The next chat gets them

- **WHEN** a new chat's first recall is about another subject
- **THEN** its packet's stance holds both lines

### Requirement: The capture rules send the question to the person

The capture rules that a reply serves and the shipped skill SHALL each say in one sentence that a line goes to a profile only after a yes, and that `reach.ask` is one line at the end of the answer, once per conversation, when a person reads it. The sentence SHALL be generic: no personal name, no product and no example of a wish. The served rules SHALL stay within the length that an installed hook renders.

#### Scenario: The rules reach an installed hook

- **WHEN** a hook with its shipped bound for the rules receives the served capture rules
- **THEN** it renders them whole, with that sentence

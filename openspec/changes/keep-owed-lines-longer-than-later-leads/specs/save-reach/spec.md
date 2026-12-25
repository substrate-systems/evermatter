# Save Reach Specification

## Purpose

Tell the assistant and the person, at the moment of a save, whether the standing lines just saved will reach every chat or only chats about their subject, and give one confirmed way to make them reach every chat.

## ADDED Requirements

### Requirement: A save says where its standing lines reach

The reply to a governed save that adds or replaces at least one line whose category or kind carries the trait `position` SHALL hold `reach` once for the whole save, in every form of the reply. A save without such a line SHALL carry none. The registry's trait SHALL decide, never a category's key or a line's words. `reach` SHALL hold `state` and `say`. `say` SHALL be one sentence that the assistant can repeat to the person as it stands, without a code, a reference or an internal name.

#### Scenario: Two lines in one save

- **WHEN** a save adds "Never uses exclamation marks." and "Gives prices with tax." as preferences to a page about invoices
- **THEN** the reply holds one `reach` with the state `when_relevant`, and its sentence names both lines

#### Scenario: A finding has no reach

- **WHEN** a save adds only lines whose categories do not carry `position`
- **THEN** the reply holds no `reach`

#### Scenario: A category that the vault marks

- **WHEN** the vault's own registry gives the trait `position` to the category `house style`, and a save adds a line with it
- **THEN** the reply holds `reach`

### Requirement: The reach has four states

`state` SHALL be the first of these that applies:

- `unknown`: the stance after the save could not be read;
- `when_relevant`: the page supplies no stance line;
- `over_bound`: the stance's own bound left out at least one of the saved lines;
- `every_turn`: the stance serves every saved line.

The server SHALL decide it from the saved page and one compile of the stance, and SHALL search no other page. A fault SHALL give `unknown` and SHALL NOT fail or hide the save.

#### Scenario: The stance cannot be read

- **WHEN** the save committed and the stance then cannot be compiled
- **THEN** the reply reports the save as done, and `reach` is `unknown`, with a sentence that says that the reach could not be checked

#### Scenario: A line without room on the global profile

- **WHEN** a line is saved on the global profile and the stance's own bound leaves it out
- **THEN** `reach` is `over_bound`, and its sentence names the line and says that no chat gets it by itself

### Requirement: A save on an ordinary page asks once about every chat

When the state is `when_relevant` and the page is not a domain profile, `reach` SHALL carry in `call` one ready preview that puts every `position` line of the save on the global profile, and `say` SHALL quote the lines and ask whether they shall apply in every chat. On a domain profile there SHALL be no call, and `say` SHALL name the subject. Without a call, `say` SHALL state where the lines reach and SHALL NOT ask.

#### Scenario: The first wish in an empty store

- **WHEN** the store holds no profile, and the first save puts "Never uses exclamation marks." on an ordinary page
- **THEN** `reach` holds the question and a call that previews a new global profile with that line

#### Scenario: A line on a subject's profile

- **WHEN** a save adds a preference to the Cooking profile
- **THEN** `reach` says that chats about Cooking get the line, asks nothing and carries no call

### Requirement: No question comes without a usable call

`reach` SHALL carry no ready call when the caller may not write the global profile, when a write of a global profile is pending, or when the source page holds a sensitivity class that the global profile does not hold.

#### Scenario: A caller that may not write the profile

- **WHEN** a caller with write access to one project only saves a preference there
- **THEN** `reach` says that the line reaches chats about its subject, asks nothing and carries no call

#### Scenario: A page with a sensitivity class

- **WHEN** the source page holds a sensitivity class that the global profile lacks
- **THEN** `reach` carries no call, so the profile does not take on the class through the link

### Requirement: The ready call previews all lines at once

The ready call SHALL be one call that this caller's surface accepts unchanged, and it SHALL be a preview. It SHALL hold every `position` line of the save, with its category and exact text, and SHALL link the global profile to the source page with a relation that needs no reason. Without a global profile it SHALL create a page of the note type whose registry role is `profile`, with no topic. With one, it SHALL change that page in place and keep every line that it holds.

#### Scenario: A global profile exists

- **WHEN** the global profile holds two lines and the save added two others on an ordinary page
- **THEN** one preview call returns a page with all four lines, one link to the source page and one proof

#### Scenario: The page already links there

- **WHEN** the global profile already links to the source page
- **THEN** the call adds the lines and no second link

#### Scenario: The call runs as given

- **WHEN** the agent sends the call without a change
- **THEN** the preview succeeds, asks for no reason for a missing link, and writes nothing

### Requirement: A stated habit is not a request

The assistant SHALL put the question of `say` to the person. The global profile SHALL change only with the proof of a preview, and only after the person's next message asks for it, unless the message with the habit already asked for every chat. When the person wants only some of the lines, the call SHALL be previewed again without the others. When the person declines or moves on, nothing more SHALL be written.

#### Scenario: The person says yes

- **WHEN** the person answers the question with yes
- **THEN** the assistant runs the preview, commits with its proof, and the global profile holds exactly those lines

#### Scenario: The person moves on

- **WHEN** the person's next message is about something else
- **THEN** the global profile is unchanged and the lines stay on the ordinary page

#### Scenario: The person wants one of two lines

- **WHEN** the person wants "Gives prices with tax." in every chat and the other line only for invoices
- **THEN** a new preview holds that line alone, and the commit uses the new preview's proof

### Requirement: The commit quotes what every chat now gets

When a save's lines are all served by the stance, `say` SHALL quote each exact line as saved and say that every new chat gets them. It SHALL NOT say so of a line that the stance does not serve.

#### Scenario: Two lines on the global profile

- **WHEN** the commit put two lines on the global profile and the stance serves both
- **THEN** `reach` is `every_turn` and its sentence quotes both lines

#### Scenario: The next chat gets them

- **WHEN** a new chat's first recall is about another subject
- **THEN** its packet's stance holds both lines

### Requirement: The capture rules send the question to the person

The capture rules that a reply serves and the shipped skill SHALL each say, in one sentence, that a line goes to a profile only after a yes and that the question of `reach` is put to the person. The sentence SHALL be generic: no personal name, no product and no example of a wish. The served rules SHALL stay within the length that an installed hook renders.

#### Scenario: The rules reach an installed hook

- **WHEN** a hook with its shipped bound for the rules receives the served capture rules
- **THEN** it renders them whole, with that sentence

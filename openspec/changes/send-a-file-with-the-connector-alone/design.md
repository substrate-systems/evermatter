# Design

## D1. The rule that bounds this change

The change `return-upload-values-not-commands` requires that no server text on the upload path tells an agent to run a command. A review of a plugin or connector cannot read what a server sends later.

A description of an HTTP interface is inside that rule by its text, and near its edge by its purpose, because the assistant writes the request itself. It reaches the assistant in a reply, so a review of a plugin does not read it. So the description is bounded: constant text in the server's public source, with no value of a ticket, no example line and no name of a program. Only the name of the status read follows the caller's tool list.

Rejected: the packaged block served by a tool, with a digest. It is a script from the server, which the rule forbids.

## D2. A topic of its own

The skill sends an assistant to `read_instructions(topic=<tool>)` for a tool's arguments. A description there would reach assistants that have the block, and some would write their own send. So the description is a topic of its own. Two texts name it, each only for a client with no skill: the send step, and the answer to the topic `upload-block`. It says first that a client with the skill follows the skill.

## D3. Beside the step for an app that cannot send

`name-a-way-on-without-the-skill` puts a step right after the send step. The topic is named in the send step itself, because it is a send. An app that cannot make the request goes on to that next step, which names the person's Home page or a page link. The topic repeats the rule of that change: a send that the client or the person refused stays refused.

## D4. Several files in one call

Each ticket of such a call takes the same request as a ticket of its own. So the one send step names the topic for the ticket of each file. Rejected: one call for each file, because it costs calls and leaves the first tickets unused.

## D5. What can go wrong

- **A directory refuses the connector for this text.** The reviewer may judge the purpose and not the wording. The text then goes, and a client with no skill has only the next step again: the Home link on Cloud, or the page link on a personal server. Nothing else depends on it.
- **An assistant with the skill writes its own send.** The topic's own first sentence and its place outside the tool topics make that unlikely. The real-model check counts it.
- **The ticket stands in a program's arguments.** The skill's block keeps it out of them; an assistant that writes its own request often does not. Another user of the same computer could read it there for a moment. This is an accepted cost: the ticket takes one file, for a short time, and only into the save or the hold that the call asked for.
- **A send without an answer, or a ticket used twice.** The file may be saved. The description says to read the upload's status, and to tell the person the answer's `outcome` and never its `reason`. An Evidence ticket with a place has no status on Exomem Cloud and still saves on arrival. The refusal of its second use begins with "Not sent", because the server cannot tell it from a ticket that it never issued. So the description says to settle a used ticket before the `outcome` is passed on. A status for that ticket would be the better repair; it is a change of its own.
- **A form without its boundary.** The server answers it as too large. The description names both causes, because the ticket still works.
- **No connection to the address.** The description leads the assistant to the step for an app that cannot send. In the real-model runs the assistant did not take that step by itself: it said that the file was not kept and offered the page link. The page link in the upload reply itself is the repair, in a change of its own.

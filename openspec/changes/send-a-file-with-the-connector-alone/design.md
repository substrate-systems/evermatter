# Design

## D1. The rule that bounds this change

The change `return-upload-values-not-commands` requires that no server text on the upload path tells an agent to run a command. A review of a plugin or connector cannot read what a server sends later.

A description of an HTTP interface is inside that rule by its text, and near its edge by its purpose, because the assistant writes the request itself. So the description is bounded: static text of the package, the same for every caller, with no value of a ticket, no example line and no name of a program.

Rejected: the packaged block served by a tool, with a digest. It is a script from the server, which the rule forbids.

## D2. A topic of its own

The skill sends an assistant to `read_instructions(topic=<tool>)` for a tool's arguments. A description there would reach assistants that have the block, and some would write their own send. So the description is a topic that only the sentence for a client with no skill names, and it says first that the block is the way where the skill is installed.

## D3. Beside the step for an app that cannot send

`name-a-way-on-without-the-skill` puts a step right after the send step for an app with no shell, no network or no skill. The topic is named in the send step itself, because it is a send. An app that cannot make the request goes on to that next step, which names the person's Home page or a page link. The topic repeats the rule of that change: a send that the client or the person refused stays refused.

## D4. What can go wrong

- **An assistant with the skill writes its own send.** The topic's own first sentence and its place outside the tool topics make that unlikely. The real-model check counts it.
- **The ticket appears in a tool call.** It does today, in the run of the block. It takes one file, for a short time, into the place that the ticket fixed.
- **A send without an answer, or a ticket used twice.** The file may be saved. The description says to read the upload's status, and to tell the person the answer's `outcome` and never its `reason`. An Evidence ticket with a place has no status on Exomem Cloud and still saves on arrival, so the description never calls such a file not saved. A status for that ticket would be the better repair; it is a change of its own.
- **A form without its boundary.** The server answers it as too large. The description names both causes, because the ticket still works.

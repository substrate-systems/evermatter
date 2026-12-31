# Design

## D1. The rule that bounds this change

The change `return-upload-values-not-commands` requires that no server text on the upload path tells an agent to run a command. A review of a plugin or connector cannot read what a server sends later.

A description of an HTTP interface is inside that rule by its text, and near its edge by its purpose, because the assistant writes the request itself. So the description is bounded: static text of the package, the same for every caller, with no value of a ticket, no example line and no name of a program.

Rejected: the packaged block served by a tool, with a digest. It is a script from the server, which the rule forbids.

## D2. A topic of its own

The skill sends an assistant to `read_instructions(topic=<tool>)` for a tool's arguments. A description there would reach assistants that have the block, and some would write their own send. So the description is a topic that only the sentence for a client with no skill names, and it says first that the block is the way where the skill is installed.

## D3. What stays without a way, and what the page must settle

A client with no way to the web cannot use the description. The send page could serve it for a ticket that is bound to a save. These points are open, and a later change settles them:

- The page reads `stored_path` and `hash`. The answer to a save-bound ticket has neither at its top level, so today's page would call a saved file not saved.
- A save-bound ticket fixes the file's name and suffix at issue. A person who picks another file has it saved under the declared name.
- For a picture, the reply tells the assistant to say that the picture was not kept, which contradicts a page link beside it.
- A held ticket has no status, so an assistant could never find a file that a person sent with one.

## D4. What can go wrong

- **An assistant with the skill writes its own send.** The topic's own first sentence and its place outside the tool topics make that unlikely. The real-model check counts it.
- **The ticket appears in a tool call.** It does today, in the run of the block. It takes one file, for a short time, into the place that the ticket fixed.
- **A send without an answer, or a ticket used twice.** The file may be saved. The description says to read the upload's status, and to tell the person the answer's `outcome` and never its `reason`. An Evidence ticket with a place has no status on Exomem Cloud and still saves on arrival, so the description never calls such a file not saved. A status for that ticket would be the better repair; it is a change of its own.
- **A form without its boundary.** The server answers it as too large. The description names both causes, because the ticket still works.

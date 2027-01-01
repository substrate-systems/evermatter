## Why

A person can tell an assistant once how they like something done. In a client without hooks, a later chat often does the job without asking memory. The server's instructions ask for recall before an answer on the person's life or work, and an ordinary job, such as labels for six jars, does not read as either.

## What Changes

- The server's instructions also ask for recall before the agent does a job for the person, because the person may have said how they want it. The recall text of `balanced` says the same. That of `maximal` already asks for recall before every substantive turn, and the hook's reminder no longer skips a job.
- General questions still need no recall.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `agent-prominence-control`: recall is asked for before an ordinary job too.

## Impact

One clause in the server's instructions, in those of the tool list for OpenAI's apps and in that list's text of `recall_context`, and shorter words elsewhere in them to stay within their limit of 900 characters. The first sentence now reads "User's memory." That agents then look first more often is expected and not shown yet: the chats of task 1.2 are still to run. A job costs one more memory call in clients without hooks.

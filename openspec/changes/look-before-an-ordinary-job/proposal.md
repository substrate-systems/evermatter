## Why

A person can tell an assistant once how they like something done. In a client without hooks, a later chat often does the job without asking memory. The server's instructions ask for recall before an answer on the person's life or work, and an ordinary job, such as labels for six jars, does not read as either.

## What Changes

- The server's instructions also ask for recall before the agent does a job for the person, because the person may have said how they want it. The recall text of `balanced` and `maximal` and the hook's reminder say the same.
- General questions still need no recall.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `agent-prominence-control`: recall is asked for before an ordinary job too.

## Impact

One clause in the server's instructions, and shorter words elsewhere in them to stay within their limit of 900 characters. The first sentence now reads "User's memory." A job costs one more memory call in clients without hooks.

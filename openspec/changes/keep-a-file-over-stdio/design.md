## Context

See the proposal. The facts that shape the design:

- A stdio server runs as a child process of the client, as the same operating system user as the agent's shell in the usual install.
- `authorization_transport.is_stdio_request` proves a stdio request. `principal` labels it `mcp-local-stdio` and resolves the owner.
- `server_transfer` saves an HTTP upload on arrival by holding its bytes and running the bound save with the held file. `held_uploads.redeem` then consumes the hold.
- The writer lease already orders writes from several processes on one vault, and an in-process command already passes `EVERMATTER_IDEMPOTENCY_KEY` to its save.

## Goals and non-goals

The goal is that a file that an agent can read in its shell is kept by its exact bytes, over stdio, in the same two steps as over HTTP. Remote shells and clients without a shell are not goals.

## Decisions

### The agent's shell reads the file, not the server

A server that opened the path would let text in a saved page steer a model into storing any file that the service can read. The shell runs under the client's own permission policy, which the person controls. This is the rule of "Exact-byte guidance states client capabilities", and it stays.

### The line carries the save, with no ticket

Over HTTP, the ticket proves authority to a listener. Here the command already runs as the vault's owner, so a ticket would prove nothing. The line carries the validated arguments as one quoted JSON value, the path, the vault and a fresh idempotency key. The command validates the arguments again, because the line can be edited before it runs.

The cost is that the arguments appear in the shell's history and in the process list of the same user. The agent already sent them in a tool call, and the HTTP line keeps only a token there. A field that marks content as sensitive carries a label, not the content.

### Only the proven stdio owner gets a line

The line gives no authority that the shell's user lacks. It is still issued only when the request is proven to be stdio and resolves to the owner. A REST key, an HTTP caller without a session and a Cloud cell keep their present answers.

### The vault and the interpreter are the server's

The line names the server's `sys.executable` and its resolved vault root. The agent's shell may have another Python, another version or another vault in its environment, and a save must not land in a different vault.

### The command holds the bytes, then runs the save

The command stages the file through `held_uploads.hold_verified_file` under a job binding, and passes the held file to the save as an arrival does. One path then owns the limits, the digest, the media checks and the duplicate answer. The command opens the file once, refuses a symlink or a special file, and hashes what it copies.

When the save is refused, the command drops its hold and says that nothing was kept. The person's file is still in place, so the agent can correct the cause and call the tool again.

## Risks

- **The vault is busy.** The save waits as any in-process save does. If the outcome is unknown, the command says so and names the same line as the safe next step, because the key makes a second run safe.
- **The store process.** In a store-mode vault only one process may commit. The command uses the route that `evermatter <operation>` uses today. The first task proves that route beside a running stdio server.
- **An older package in the line.** The line runs the server's own interpreter, so the command and the server share a version unless an upgrade replaced the package while the server ran. An unknown command then fails before any write.

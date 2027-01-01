# Answer a recall at its deadline

## Why

Every MCP call carries a deadline, but a recall keeps it only by cooperation: each stage looks at the clock before it starts. A stage that waits for a lock, or that computes for long, looks at nothing. The recall then runs far past its deadline. The client gives up first and shows a failure of the tool, so the person is not told that memory was simply too slow. Many clients then send the same recall again while the first one still runs.

Two smaller faults make a slow recall worse:

- A skills and Records listing that the deadline cut is served as complete. What was not decided in time looks as if it did not exist.
- On the empty turn that a hook sends at the start of a session, the listing runs before the domain profiles and can use all their time. That turn has no words, so nothing in the listing depends on the order.

Nobody can say today where such a recall waited, because no record of it exists.

## What Changes

- An MCP recall answers at its deadline, also when a stage does not look at the clock. The reply says that memory was not checked in time and what to do next. It never says or suggests that memory holds nothing.
- The work that the caller no longer waits for delivers nothing that is given only once.
- A recall that is still running some seconds after its deadline leaves one local record of where its threads were.
- A listing that the deadline cut says that items may be missing, and the caller does not hold it as complete.
- An empty turn compiles the profiles before the listing, and the registers of the served profiles keep a small share of the time.

## Capabilities

### Modified Capabilities

- `connector-request-budget`: the hard end of a recall and the record of an overrun.
- `vault-skills`: a cut listing says so.
- `domain-profiles`: the order on an empty turn, and the share of the registers.

## Impact

`server.py` gets one middleware, `command_surface.py` one queue for what is given once, which `egress.py`, `upkeep.py` and the read door hand over to, `authorization_transport.py` its own threads for the check of a late reply, `request_budget.py` the state of a call that its caller left, and `thread_dump.py` a second kind of dump. `context_views.py`, `skills_context.py` and `commands.py` change for the listing, the profiles and the registers. No stored data, tool schema or setting changes. A recall that ends before its deadline is not affected.

Out of scope: the cause of each long wait, which the record is meant to show; other tools than recall; and the REST and CLI doors, whose hook clients already stop waiting by themselves.

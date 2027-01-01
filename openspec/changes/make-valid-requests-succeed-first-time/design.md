## Context

`AGENTS.md` already asks for a short outcome, an error that names what to change, and equal validation in preview and commit. It does not say when a refusal is allowed at all, how success is counted, or when a kind of failure is closed.

## Decisions

### 1. Seven grounds for a refusal

| Ground | The request is refused because |
|---|---|
| `unseen_change` | it would overwrite a change that the caller has not seen |
| `weaker_privacy` | it would give a page or a line weaker protection |
| `two_meanings` | the input fits two or more things, and the reply names them |
| `needs_person` | the person must decide, for example before a deletion |
| `missing_fact` | a value is missing that only the caller can know |
| `not_possible` | the named thing does not exist, or the operation cannot apply to it |
| `temporary` | the service could not finish within the time budget of the request |

"Another spelling", "unknown field", "too long" and "wrong place for a field" are not grounds. Such an input is read when it has one meaning. Otherwise its ground is `two_meanings`, `missing_fact` or `not_possible`.

The set is closed because code and a test act on it. It is an attribute of a refusal, not a vocabulary of the vault.

### 2. The ground stands in one data file

`src/evermatter/refusal_grounds.yaml` maps each refusal code to its ground. The guard test collects the codes that the source raises and compares both sets. Codes that exist today and have not been judged stand in a list that may only become shorter, as in `openspec/strict-baseline.json`.

Rejected: an argument on each raise. It touches every call site, and a wrapper that forwards a code would need the ground as well.

### 3. One meaning is a strict test

An input has one meaning when case, space, hyphen, underscore, plural or a declared alias leads to exactly one known thing, or when exactly one known thing is one typing slip away. The reply names the reading when it differs from the input by more than spelling. Evermatter never fills in a date, a verdict, a person or a weaker privacy class.

### 4. Counting

The counter `evermatter_tool_calls_total` gets the outcomes `done`, `accepted`, `not_done` and `unknown` in place of `success` and `failure`. The outcome is read from the structured result, not from the fact that a reply was returned. When an accepted save ends, the service counts its end once, in a separate counter, so that both can be compared.

A call is not a request. The share of requests that succeed at the first try needs the order of calls in a session, which the counter does not hold. The counter therefore gives an upper bound, and a report must call it so.

### 5. When a kind of failure closes

A kind is a cause, not a message. It closes when its repair is released, a test fails without the repair, and a count over seven days of use finds no new case. It opens again with the first new case. "No use in those days" is not "no case".

## Risks

- A reading can be wrong although it is the only one. The reply names it, and the save can be changed.
- A wider reading can hide an error of the agent. The counter keeps the number of readings for each tool.
- The guard test reads code names from the source. A code that is built at run time escapes it. Such codes are listed by hand.

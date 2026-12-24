## Why

Tests cannot show every slow command. How long a call waits depends on the vault and the load of the service that it runs on, so an installed service must judge its own calls. A call that no live bar covers is recorded, but it can never miss. So every sub-second command needs a live bar.

## What Changes

- **Every sub-second command gets a live bar**, whether Python or the core serves it. The service judges its real calls from the call ledger, which survives a restart.
- **Each name has one state**: `met`, `just under the mark`, `slow`, `slow in bursts` or `not known yet`. The fetches of the hook can also read `late at the hook` or `recovering`. Each state comes with its counts. `met` needs a full block of calls whose p95 is within the bar, so a command without evidence never reads as met. The doctor also counts every slow call of the last 14 days, so no state hides one.
- **Python and the core are judged apart under one name.** The calls of one neither reset nor cover the evidence of the other. Calls that the core refused and Python served are a third kind.
- **A confirmed miss opens one item.** The doctor check fails while it is open, and the client's bootstrap names it. It says which implementation is slow, since when, and which release last met the bar.
- **The recalls that the retrieve hook makes are judged too.** They come over REST, so they had no ledger row. The hook tells with its next fetch whether the last one arrived in time. The service judges that share for the start of a chat and for prompts, beside its own time. The share for prompts opens no item yet.
- **An item closes only on evidence.** A full passed block of the same implementation closes it. The item for calls that the core refused also closes after such a block of the core's own calls, with no counted refusal meanwhile. While the call ledger is off, unknown calls do not count as no calls. The owner closes an item that no call decides any more, such as that of a core that is switched off.

The judge changes nothing by itself. It turns no switch, stops no release and gates no pull request.

## Capabilities

### New Capabilities

- `core-command-judge`: how an installed service judges its sub-second commands, what each state means, and when an item opens and closes.

### Modified Capabilities

- `call-ledger`: a rotation leaves room for the next calls, one that stops partway loses no row, each row names what served the call, and a recall over REST leaves a row.
- `agent-bootstrap-contract`: the `latency` block also names each open item, to every client.

## Impact

- **Code.** The call ledger gains the implementation and the release that served each call. `latency_watch.py` gains the judge, the latency contract gains the live bars, and `evermatter logs` gains `close-item`. The retrieve hook sends one more header, which an older service ignores.
- **Related changes.** `move-the-evermatter-core-to-rust` owns the switch of each command. A check of the work that a pull request adds is a later change of its own. `latency-measurements.yml` keeps its nightly report.
- **Operations.** The doctor's latency check names each slow command with its counts. Its details list every name with its state.

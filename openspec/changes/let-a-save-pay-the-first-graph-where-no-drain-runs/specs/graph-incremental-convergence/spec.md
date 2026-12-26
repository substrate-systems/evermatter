## MODIFIED Requirements

### Requirement: A queued repair is not rescheduled as a whole-vault rebuild

When the incremental pass enqueues the affected paths, the durable queue owns that repair.
The dispatch layer SHALL NOT then register a whole-vault rebuild for the same checkpoint.
Registering one runs the expensive path on exactly the bail-outs this capability exists to
make proportional, leaving the queue as overhead beside the whole-vault rebuild rather
than a replacement for it.

The distinction SHALL rest on an enqueue that actually succeeded, not on the deferral
alone. A fallback that registers its own whole-vault rebuild also reports a deferral, and
a queue write that failed falls back to a rebuild by design; in both cases the queue does
not own the repair and the rebuild is correct.

A write whose repair is queued SHALL report the graph as pending in its terminal, with a
code distinct from a rebuild that is still running. Nothing is rebuilding, so an operator
reading a rebuild-in-progress code would look for a flight that does not exist, and the
two states converge on different timescales. The terminal SHALL prove this from durable
state — a committed checkpoint the sidecar has not acknowledged, with work still queued
against it — because a repair the queue owns has no registration to observe.

A write that has not converged SHALL NOT be reported identically to one whose graph is
current. Absent this outcome the response is byte-identical to a converged write, which is
the single failure the pending outcome exists to prevent.

#### Scenario: A queued repair schedules no rebuild

- **WHEN** the incremental pass enqueues the affected paths for a committed checkpoint
- **THEN** the dispatch reports the repair as queued
- **AND** no whole-vault rebuild is registered for that checkpoint

#### Scenario: A queued repair still reports pending

- **WHEN** a write commits with its graph repair queued and no rebuild registered
- **THEN** the terminal reports the graph as pending with a queued-repair code
- **AND** the response is distinguishable from a write whose graph is current

Only a caller whose contract is not a converged graph SHALL defer: a mutation request, a
direct mutation guard, a receipted parent handoff, or a background caller inside the join
waiver. Such a caller SHALL NOT run a whole-vault pass on its own thread for the repair
it defers. A deferral without a checkpoint leaves its queued paths to the drain, and a
whole-vault disposition becomes the full-rebuild marker; a marker that cannot be written
is paid on the caller's thread. A background caller SHALL also leave a standing
full-rebuild marker to the drain, except in a server without one (below). In the
vault's server, a request without derived custody that writes no graph
input still converges that marker, because the explicit fast-acknowledgement rollback
restores that synchronous path. A direct library caller returns a leaf result with nowhere to put a pending
outcome, and its contract is a converged graph. Deferring for such a caller does not
merely under-report — it changes what the next call in the same process observes,
because the graph that used to be current by the time that call ran no longer is. The
predicate SHALL be the same one that decides whether a caller joins a registered rebuild:
the caller that joins is precisely the caller that must not defer.

A covering graph_sync acknowledgement, one whose generation and checkpoint hash equal the
dispatch's checkpoint, SHALL route a deferring caller to the incremental path rather than
to a whole-vault rebuild. A standalone caller in that state still registers and joins the
rebuild.

A standing full marker owns the whole-vault pass for a caller that may stop at queued.
When such a caller meets a whole-vault fallback or an unproven predecessor while the
marker stands, it SHALL queue its own paths at its generation, advance the marker over
that generation, and report a queued-repair code. It SHALL NOT register a second pass.
With no standing marker, or when the enqueue or the marker advance fails, the caller
registers the pass as before.
The vault's server is the exception when it is not in store mode and its graph drain is
switched off, could not start or died. There a caller that may stop at queued and has a
checkpoint SHALL register the pass; a deferral without one still leaves the marker
standing. A command, a standby and a server that has not tried to start its drain yet
SHALL leave the marker to a drain, because no process can see another's.

When a dispatch fails for a caller that may stop at queued, and the failure is one that
may not mark the registry (a busy boundary, a refused publication, a moved projection or
a rebuild already running), the caller SHALL queue the write's own paths at its
generation and report a queued-repair code. Such a failure says that the registry
observed the write and only this projection did not publish. An unclassifiable failure
marks the whole vault, so it registers the pass as before, and so does a failed enqueue.

The file watcher SHALL NOT mark a graph fan-out that it could not complete as an external
change when that repair is already owned: a whole-vault marker stands, or the batch's own
dispatch registered a rebuild or left every graph input of the batch on the queue. Such a
mark only fenced later writes. A marker that cannot be read is an unknown scope, and the
watcher still marks the whole vault.

#### Scenario: A background caller stops at queued

- **WHEN** the file watcher or a receipt replay dispatches a graph refresh that defers
- **THEN** the affected paths are queued or the full-rebuild marker is advanced
- **AND** no whole-vault pass runs on that caller's thread

#### Scenario: A covering acknowledgement keeps a deferring write incremental

- **WHEN** the graph is unavailable and its graph_sync acknowledgement equals the
  dispatch's checkpoint
- **THEN** a deferring caller takes the incremental path and registers no rebuild
- **AND** a standalone caller in the same state still converges through a rebuild

#### Scenario: A write behind a standing full marker registers no second pass

- **WHEN** a mutation request needs a whole-vault pass while a full-rebuild marker stands,
  outside a server without a drain
- **THEN** its paths are queued at its generation and the marker covers that generation
- **AND** the request reports a queued-repair code and registers no rebuild
- **AND** a request whose paths cannot be queued still registers the pass

#### Scenario: A save in a server without a drain pays the standing full marker

- **WHEN** a request or a background caller with a checkpoint needs a whole-vault pass
  while a full-rebuild marker stands, in the vault's server, whose drain is switched off,
  could not start or died
- **THEN** one pass is registered and runs off the caller's thread
- **AND** its publication retires the marker it observed
- **AND** a drain that starts later runs no whole-vault pass for that debt

#### Scenario: A command leaves the standing full marker to a drain

- **WHEN** a command or a standby saves while a full-rebuild marker stands
- **THEN** its paths are queued and no whole-vault pass runs in its process, also when a
  part of the save writes no graph input
- **AND** the graph stays unavailable until the vault's server pays the marker or an
  explicit graph rebuild runs

#### Scenario: A background dispatch that meets a busy boundary queues its paths

- **WHEN** a background caller's graph dispatch fails because another graph operation
  holds the vault mutation boundary
- **THEN** the write's paths are queued and the dispatch reports a queued-repair code
- **AND** no whole-vault pass runs
- **AND** an unclassifiable dispatch failure still registers the pass

#### Scenario: An owned fan-out repair is not marked as an external change

- **WHEN** a watcher fan-out leaves the graph not current while a whole-vault marker
  stands or the batch's receipts are queued
- **THEN** the watcher marks no external change
- **AND** later governed writes to those paths are not fenced

#### Scenario: A standalone caller still gets a converged graph

- **WHEN** a direct library caller's incremental pass enqueues its affected paths
- **THEN** the dispatch does not report the repair as queued
- **AND** a rebuild is registered so the caller's contract of a converged graph holds

#### Scenario: A failed enqueue still earns a rebuild

- **WHEN** the queue write fails and the pass falls back to a whole-vault rebuild
- **THEN** the dispatch does not claim the repair is queued

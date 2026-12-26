# Let a save pay the owed graph in a server that has no drain

## Why

A full-rebuild marker records that the whole graph must be built again, and the graph drain pays it. The current rule lets that marker own the build for every request: a save that meets it queues its own pages and registers no build. This is right in a server whose drain runs. A server whose drain is switched off, could not start or died has nobody to pay the marker.

The first build of a graph now raises this marker too, and so does the first save after such a build. In a server without a drain, that save then leaves its build to nobody, and every answer that needs the graph stays unavailable. Before the marker was raised there, the save built the graph itself.

## What Changes

- In the vault's server, when it is not in store mode and its drain is switched off, could not start or died, a caller that may stop at queued and has a checkpoint registers the whole-vault pass although the marker stands. This covers requests, the file watcher and the server's own fan-out of a save. The publication of that pass retires the marker, so a drain that starts later does not build again.
- Everywhere else the standing marker keeps the pass. A command and a standby queue their pages, because no process can see whether another one drains the vault. A whole build beside a running server would hold up its saves, and the server would build a second time.
- A server that is still starting leaves the marker to its drain. It answers saves before its drain starts, and each of those saves would otherwise run a whole build. The rule reads "has not tried to start its drain yet", which has no time limit, and a drain that was stopped at shutdown reads the same.
- A store-mode server has no drain by design and refuses a whole build, so the exception does not cover it.
- Three existing sentences and one scenario change with this:
  - "A background caller SHALL also leave a standing full-rebuild marker to the drain" now excepts a server without a drain.
  - A request without derived custody that writes no graph input converges the marker on its own thread. This now holds only in the vault's server. Without the limit, a command that writes such a file behind a marker runs the whole build in its own process.
  - "With no standing marker, or when the enqueue or the marker advance fails, the caller registers the pass as before" gets the server without a drain as a further case.
  - The scenario "A write behind a standing full marker registers no second pass" excludes a server without a drain.

## Cost

- A server without a drain runs one whole build for each standing marker, and one more when a save lands while that build runs. The builds run off the threads of the saves that register them.
- `EVERMATTER_DISABLE_GRAPH_DRAIN` changes its meaning. It still stops the drain. It no longer prevents a whole build: behind a marker, the next save or watcher batch in that server starts one, and the drain's wait for a quiet vault does not hold it back.
- A vault that only commands use waits longer. See the first known gap.

## Impact

- Spec: `graph-incremental-convergence`, one modified requirement. Its other rules and scenarios stay as they are.
- Code: `epistemic_graph.py` (`_standing_marker_owns_the_pass`, `request_outside_the_server`), `graph_drain.py` (`server_without_a_drain`), `graph_sync.py` (`bound_to_a_service`), `index_sync.py` (`upsert_after_write`).
- No reply field, stored format or new setting.

## Known gaps

Each of the first two needs a signal that one process can read about another, and a change of its own. No date is set.

- A vault that only commands use waits behind a marker until a server runs for it. This happens when a server built its first graph and no save followed in that server: the next command raises the marker and leaves it. An explicit graph rebuild (`maintain_memory`, mode `reconcile`, with `rebuild_graph`) also builds the graph. The reply says that the graph is unavailable, and does not name either way out.
- With no marker standing, a command that needs a whole-vault pass builds it in its own process, also beside a running server. This change does not touch that.
- In a process without a drain, path receipts wait for one, as before. They leave a graph that published as current available. Two cases leave it unavailable until a drain or an explicit graph rebuild runs:
  - A save whose repair covers only some paths, and is deferred with a checkpoint, withdraws the graph's availability.
  - A build of a graph that already has an acknowledgement can publish behind a change that lands in it. The changed pages are then queued and the graph is not current. The first graph has none, so a save during its build ends with a current graph.

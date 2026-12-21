# Amendments to the lifecycle checkpoint cases

Each amendment changes a case after a run. It names the run that exposed it and the reason.

1. `resumed`: add a `Wrenfield` entity page and wikilink it from the episode and the closure insight.
   The first run's notes named the project only in plain text. Notes that Evermatter writes link the
   entity they are about, so the unlinked vault did not model a real one. The key is unchanged.
2. `resumed`: record the episode through `save_episode` at its case time, instead of writing the file.
   The hand-written episode did not carry the recorder's file name, so recall's recent-episode block
   could never serve it. The first runs also served recall without its keyword index or link graph;
   the driver now builds both before the client starts. The key is unchanged.

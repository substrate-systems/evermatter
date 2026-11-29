## Decisions

Use the existing read-beside admission and open one dedicated read-only connection on the caller's thread. Pass the pinned connection to row selection. Start the existing Records query budget after link preparation, at the same point as the ordinary route.

A store snapshot and a new query session each pin their own version. If an append commits between them, the query can pair a fresh row with an old source proof. A shared session removes that mismatch. The same session also keeps the connection's read-only main database and its bounded temporary work.

Open the snapshot when dispatch sees competing store work, the query covers an admitted summary collection, and current owner and connector proof permit unrestricted reading. Check a bounded set of held candidates before using the snapshot. A held candidate for the collection or an incomplete check uses ordinary dispatch. An idle store also uses ordinary dispatch. Restricted reads, typed queries, old typed-v1 storage, saved views, items or derived collections, named rows, aggregates, and audit history keep that route. When query readers are full or uniform release cannot be proved, ordinary dispatch decides any refusal. Keep errors after an admitted query begins on its existing release path.

Open and pin the dedicated connection without a SQLite lock wait, even before the query deadline starts. Release the writer checkout once the snapshot is ready. A sourced append can then take the writer exclusively while the query reads. Treat a request as active as soon as the store thread takes it.

Use ordinary dispatch when the owner carries a delegated authorization session. Field resolution after that session expires may need import history.

Use the uniform release proof to name a complete summary snapshot. Apply the query session's capped row count before selecting a page. Read the default date sample through the summary's ordered key index, with a cap on visited history. If that cannot prove the sample, charge each detached selection scan to the same allowance. A packing limit may fall back to a whole read when the shared allowance covers that read.

Resolve the owner field plan directly from the manifest. Import history determines grants for restricted callers and the classification proof shown by inspection.

Check writer ownership before and after the coordinator wait. Keep the writer available for the short release phase and let any handoff wait for that phase. Recheck contributors during filtering and return the reader slot before preparing disclosure receipts. Obtain the lifecycle proof before receipt admission so replay never holds the append lock. At admission, confirm local owner authority and uniform summary access in one fresh read-only transaction. Require the pinned page's policy, access, and connector proof to match. This covers the count and pagination, even for rows beyond the page. Recheck the sealed contributors by key and confirm the lifecycle marker binding. An append can leave these release conditions intact. The local owner proof needs no import history. Use the same proof before releasing a page without a receipt. The first canonical read fixes which commits the release sees. This proof cannot wait on the coordinator or the SQLite writer. Once the receipt commits, return its page. Preserve the existing refusal path when no page was built. Import progress keeps its existing pooled snapshot and checkout.

Discard a page whose contributors changed before release. Try one fresh snapshot on the caller's thread. Share the original CPU, wall and row-visit allowances with the retry. If the fresh snapshot is unavailable or changes again, return a retryable refusal.

The Records load target calls for filtered pages at p95 within 300 ms at 5,000 rows and one second at 100,000 rows. Compare the same public query before and after at both sizes. Hold the store thread in a separate run to show that the query can still answer. Pause a query after it establishes its source proof, append a row, and verify that the query and its snapshot stay together.

## Why

Vector search had three forms: the in-memory scan that every install uses by default, a search through `sqlite-vec` tables that `EVERMATTER_VEC_BACKEND=sqlite-vec` turned on, and a binary-quantized form of that search that `EVERMATTER_VEC_QUANT=binary` turned on. The two opt-in forms added a second copy of every vector to the sidecar, a native dependency, a fallback path and their own tests, and every change to a sidecar writer had to keep them in step. Nothing turns them on by default.

## What Changes

- Vector search has one form, the in-memory scan, or the stored rows block by block in disk mode. Its results and its work are unchanged.
- **BREAKING** for an install that set one of them: `EVERMATTER_VEC_BACKEND` and `EVERMATTER_VEC_QUANT` are no longer read. A process that still has one starts and searches as if it had neither, with no error.
- The `sqlite-vec` dependency leaves the `embeddings` and `embeddings-onnx` extras. Doctor no longer reports it.
- A sidecar that still holds the old `vec0` tables opens, takes writes and is searched without the extension. The tables stay where they are and nothing reads or writes them.
- `scripts/latency_curve.py` loses `--vec-backend`.

## Capabilities

### Modified Capabilities

- `find-recall-efficiency` loses the SQL-native and quantized search, and says that vector search has one form.
- `live-index-freshness` loses the synchronization of vector tables.
- `multilingual-recall` no longer names the vector tables among the readers of the vector width.
- `install-readiness` no longer names `sqlite-vec` among the dependencies that a hybrid service needs.

## Impact

`vecstore.py` and `vector_index_common.py` are removed, with their uses in `embedding_index.py`, `clip_index.py`, `embeddings.py`, `read_engine_settings.py` and `doctor.py`. `pyproject.toml` and the lock files lose `sqlite-vec`. The sidecar registry keeps the names of the old tables, so that its walk passes over them. No stored row changes and no vector is encoded again. The licence record of the published images is generated from released images, so it drops the package when it is next regenerated.

## Rollback

Revert the commit. An earlier release that has `sqlite-vec` turned on compares only row counts between the blob tables and the old vector tables, as it does after the setting has been off for a while, so a row that was replaced in the meantime is not noticed. Deleting the sidecar and letting it build again removes that doubt.

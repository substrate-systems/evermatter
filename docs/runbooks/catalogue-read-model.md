<!-- authority:non-specification -->

# Catalogue read model

Use this runbook to check which reader served a store and to size its cache.

## Read the status of the serving process

A separate command starts with empty caches. The resource report of the process that served the request contains `caches.find.read_model` once it loads search.

1. Check `mode` for the configured value of `EVERMATTER_READ_MODEL`.
2. Check each vault's `engine` for the reader that holds its current generation.
3. Compare `fallbacks` across two reports for the reasons requests used the original reader.
4. Check `evictions_by_reason` for the limit that removed a key or a vault.

The default mode is `off`. The process can build a `python` or `native` generation in store mode.
In `parity`, the original reader answers and the process counts differences in `parity_differences`.
A null generation means the vault has no published read model.
If `module_missing` increases, the process requested the native reader without a matching companion wheel. The Python reader can still serve.
File stores use the original reader.

## Size the cache

The default budget for one vault is 1 GiB. The process budget is twice that amount.
Both count the logical payload of published generations. Resident memory also includes allocator overhead, requests holding older generations, builds in progress and other caches.

For example, 50 million distinct page and term pairs take 400 million bytes for two 32-bit integers per pair.
The remaining budget covers the vocabulary, compressed postings, page and entry fields, edges, statistics, and release decisions.
Posting sizes depend on term distribution. Use `bytes_by_structure` for the actual mix.
The process budget can hold two vaults at the vault limit or more smaller vaults.

| Setting in bytes | Default | Effect |
| --- | ---: | --- |
| `EVERMATTER_READ_MODEL_MAX_BYTES` | 1073741824 | The reader drops cached listings and least recently used keys. If the base tables exceed the limit, the original reader answers. |
| `EVERMATTER_READ_MODEL_PROCESS_MAX_BYTES` | 2147483648 | The process evicts the least recently used vault. Its next request starts a bulk load. |

`key_count` means the number of keys reached its own bound. `key_bytes` means the vault budget removed a key.
`vault_cap` and `process_cap` identify the budgets that removed a generation.
A limit of zero leaves no room for a generation. Invalid values use the default and produce a warning.

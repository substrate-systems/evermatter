## 1. Reranker preload policy

- [x] 1.1 Add `mode.preload_reranker()` and the `EVERMATTER_PRELOAD_RERANKER` override, and report it in `mode.resolved()`; verify with the mode tests.
- [x] 1.2 Make warm-up preload the reranker only when `preload_reranker()` holds, and otherwise mark it ready without loading it; verify that a subprocess warm-up with preload on imports no torch.
- [x] 1.3 Update the preload and reaping docstrings and the documentation of the resource modes; verify the strict OpenSpec gate and the privacy gate pass.

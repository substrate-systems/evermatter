## Reranker preload

The worker hides CUDA during normal service. Off macOS, the device probe can choose the CPU in that case without importing torch.
Cache cleanup and memory reporting check for an existing torch module and an initialised CUDA context first.

The resource policy decides whether warm-up loads the reranker. Both boot paths run the same warm-up.
When the policy skips the load, warm-up marks the component ready so a request can load the model.
The first rerank can take longer. A service that needs the model at startup can enable both model preload and reranker preload.
The existing idle policy still applies after the first use.

# Tenant lock version 1 test vectors

`tenant-lock-v1-vectors.json` is the machine-readable conformance vector file for the version 1 tenant-lock key contract in `openspec/changes/make-cloud-cells-operator-resistant/design.md`, section D3. It covers the HKDF labels, the PRF input, wrap envelopes and their authentication failures, the password path, code decoding and files, the ceremony and escrow key encodings, and the content key labels. It does not cover the unlock channel's HPKE format; task 5.2 owns that format.

The browser module and the node agent must each pass these vectors in their own test suites. The generator is deliberately independent of both consumers: it is Python and uses `cryptography`, while the browser module is TypeScript and the node agent is a separate implementation. The age secret-key bech32 encoding is implemented in the generator itself.

Regenerate the file from the repository root:

```
uv run --frozen python scripts/tenant_lock_vectors.py
```

Check that the committed file is byte-for-byte reproducible:

```
uv run --frozen python scripts/tenant_lock_vectors.py --check
```

All inputs are invented test values. Fixed salts and nonces exist only so independent implementations can compare exact bytes; production must use fresh random values where the design requires them.

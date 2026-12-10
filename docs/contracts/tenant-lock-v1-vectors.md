<!-- authority:non-specification -->

# Tenant lock version 1 test vectors

`tenant-lock-v1-vectors.json` is the machine-readable conformance vector file for the version 1 tenant-lock key contract in `openspec/changes/make-cloud-cells-operator-resistant/design.md`, section D3. It covers the HKDF labels, the PRF input and output-length refusals, wrap envelopes and their staged failures, the unpadded base64url transport form, the password path and refused Argon2id parameters, code normalisation and files, the ceremony and escrow key encodings, and the content key labels. It does not cover the unlock channel's HPKE format; task 5.2 owns that format.

The browser module, the node agent and the platform's verifier each pass the sections they implement, in their own test suites. Section D3's "Test vectors" bullet in the design lists the sections of each. A consumer matches the refusal, not the `reason` text; a wrap negative case still matches its `expected_failure_stage`. The generator is deliberately independent of every consumer: it is Python and uses `cryptography`, while the browser module is TypeScript and the node agent and the platform's verifier are separate implementations. The age secret-key bech32 encoding is implemented in the generator itself.

`hkdf.cell_bound_cases` are generic label and info-layout fixtures: their `input_role` is `stand_in_key`, so a wrap-label output there is not an operational wrap key. The operational chains carry `role: purpose_specific_vector` and an `input_role` naming their real input: `real_prf_output`, `real_argon2id_output` or `real_code_bytes`. Wrap negative cases name an exact `expected_failure_stage` of `length`, `format_byte` or `authentication`, and `wrap_envelopes.transport` carries the unpadded base64url form that a client accepts and the padded form that it must refuse. Section D3 of the design defines both rules, the code file's title lines and date format, and the Argon2id bounds; the vectors only exercise them.

`password.refused_parameter_cases` includes, for each of the memory cost, the iteration count and the lane count, a fractional, a missing and a string-valued case, which a client refuses as not whole numbers, like an out-of-bound value, a case with no salt length, and a null version and a null output length. A boolean or null cost field is refused too, but no vector carries one, because a numeric comparison in JavaScript treats true and null as 1 and 0, and every lower bound refuses those. A missing field is an absent key in the case's `parameters`. `version_hex` in a case is a convenience copy of `version`, not a row field, and the null-version case has none. `password.accepted_row_cases` holds rows that a client accepts: the enrolment values, a row with whole-number floats, and a row that carries no version or output length.

`password.upper_bound_cases` holds one accepted case at the upper bounds (m = 262144 KiB, t = 8, p = 8), so a client that treats a bound as exclusive fails it.

`password.compatibility_cases` holds `compatibility_ligature_and_no_break_space`, a password whose NFC and NFKC forms differ (a U+FB01 ligature and a U+00A0 no-break space), so a client that normalises with NFC instead of NFKC derives a different key and fails.

Regenerate the file from the repository root:

```
uv run --frozen python scripts/tenant_lock_vectors.py
```

Check that the committed file is byte-for-byte reproducible:

```
uv run --frozen python scripts/tenant_lock_vectors.py --check
```

All inputs are invented test values. Fixed salts and nonces exist only so independent implementations can compare exact bytes; production must use fresh random values where the design requires them.

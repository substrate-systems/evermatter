<!-- authority:non-specification -->

# Changes to the Rust read engine

The rules that a tool can check are in `[lints]` of `native/read-engine/Cargo.toml`. This file holds the rest.

- **Before each commit** run `bash native/lint.sh`. Clippy checks all targets. CI runs the same script. Do not run `cargo fmt` over the crate.
- **The Rust version** is the one in `rust-toolchain.toml` at the root of the repository. rustup installs it on the first `cargo` call from inside the repository. Do not build with another one: the compiler brings the Unicode tables that `fold.rs` depends on, and a test there fails when they differ. To change the version, change it there and in `rust-version` of `Cargo.toml`, and check `AGES` and `RECLASSED` in `fold.rs` against the new tables.
- **One Rust test:** `cargo test --locked --manifest-path native/read-engine/Cargo.toml NAME`.
- **One comparison with Python:** `PYTHONPATH=tests uv run python -m pytest -p conftest native/FILE.py::TEST`. It builds the engine first, or uses the one that `EVERMATTER_READ_ENGINE_BINARY` names.
- **What CI runs:** the lint, the Rust tests and every module of `native/run_tests.py` run on a pull request that changes a path of `NATIVE_PATHS` (`scripts/ci_change_scope.py`), and on each Full run: nightly, for a release and by manual dispatch. A merge queue run, a push to `main` and a release pull request run none of them. Put a new module in one part of `native/run_tests.py`.
- **All public cases:** the scoreboard, as `benchmarks/read_conformance/README.md` says. Add a case for each new form that the engine answers.
- **A new operation** has a module with two functions. `admit` takes every decision that needs no store. `serve` reads inside one window. Name both in `admit` and `run` of `engine.rs`, add the operation to `Op` in `protocol.rs`, and add its command to `_OPERATIONS` in `src/evermatter/read_door_serve.py`. A new form of an operation goes into the module of that operation.
- **A constant that Python also has** gets a doc comment that starts with `module.NAME`. `tests/test_read_engine_literals.py` then holds the two equal.

## What must go back to Python

Return a `Reason` when the engine cannot prove that its reply is Python's: an argument or a field that it does not render, an index behind the store, a deletion or an access rule that it does not decide, any caller but the owner. Never guess, leave a part out or answer an error. The caller loses only time by a refusal, but keeps a wrong reply. Use the most exact reason, because the reasons say what to port next.

A panic ends the whole process and every read in it. Return a `Reason` for data that a store, a file or a frame can hold. Keep `expect` for what the lines above it prove, and write that proof as its message.

<!-- authority:non-specification -->

# Changes to the Rust read engine

The rules that a tool can check are in `[lints]` of `native/read-engine/Cargo.toml`. This file holds the rest.

- **Before each commit** run `bash native/lint.sh`. It lints the crate with the Rust version that its manifest declares, so it also finds what that version refuses. CI runs the same script. Do not run `cargo fmt` over the crate.
- **One Rust test:** `cargo test --locked --manifest-path native/read-engine/Cargo.toml NAME`.
- **One comparison with Python:** `PYTHONPATH=tests uv run python -m pytest -p conftest native/FILE.py::TEST`. It builds the engine first, or uses the one that `EVERMATTER_READ_ENGINE_BINARY` names.
- **What CI runs:** a pull request runs the test modules of `native/` that it changes and every test in `native/access_tests.txt`. Main runs them all. Put a new module in a part of `native/run_tests.py`, and a new test of what a caller may see in that list.
- **All public cases:** the scoreboard, as `benchmarks/read_conformance/README.md` says. Add a case for each new form that the engine answers.
- **A new operation** has a module with two functions. `admit` takes every decision that needs no store. `serve` reads inside one window. Name both in `admit` and `run` of `engine.rs`, add the operation to `Op` in `protocol.rs`, and add its command to `_OPERATIONS` in `src/evermatter/read_door_serve.py`. A new form of an operation goes into the module of that operation.
- **A constant that Python also has** gets a doc comment that starts with `module.NAME`. `tests/test_read_engine_literals.py` then holds the two equal.

## What must go back to Python

Return a `Reason` when the engine cannot prove that its reply is Python's: an argument or a field that it does not render, an index behind the store, a deletion or an access rule that it does not decide, any caller but the owner. Never guess, leave a part out or answer an error. The caller loses only time by a refusal, but keeps a wrong reply. Use the most exact reason, because the reasons say what to port next.

A panic ends the whole process and every read in it. Return a `Reason` for data that a store, a file or a frame can hold. Keep `expect` for what the lines above it prove, and write that proof as its message.

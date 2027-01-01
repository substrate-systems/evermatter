<!-- authority:non-specification -->

# Changes to the Rust read engine

The rules that a tool can check are in `[lints]` of `native/read-engine/Cargo.toml`. This file holds the rest.

- **Before each commit** run `bash native/lint.sh`. Clippy checks all targets with the Rust version that the manifest declares, so it also finds what that version refuses. It runs no test with that version. CI runs the same script. Do not run `cargo fmt` over the crate.
- **After a change to `Cargo.toml` or `Cargo.lock`** run `bash native/dependencies.sh`. It refuses a crate with a published security notice, a withdrawn version, a source other than crates.io and a declared crate that no code uses. CI runs it on a pull request that changes one of these files. `native/deny.toml` says how to accept a notice that does not reach the engine.
- **One Rust test:** `cargo test --locked --manifest-path native/read-engine/Cargo.toml NAME`.
- **One comparison with Python:** `PYTHONPATH=tests uv run python -m pytest -p conftest native/FILE.py::TEST`. It builds the engine first, or uses the one that `EVERMATTER_READ_ENGINE_BINARY` names.
- **What CI runs:** the lint, the Rust tests and every module of `native/run_tests.py` run on a pull request for which `builds_the_engine` in `scripts/ci_change_scope.py` says so, and on each Full run: nightly, for a release and by manual dispatch. A merge queue run, a push to `main` and a release pull request run none of them. Put a new module in one part of `native/run_tests.py`.
- **All public cases:** the scoreboard, as `benchmarks/read_conformance/README.md` says. Add a case for each new form that the engine answers.
- **A new operation** has a module with two functions. `admit` takes every decision that needs no store. `serve` reads inside one window. Name both in `admit` and `run` of `engine.rs`, add the operation to `Op` in `protocol.rs`, and add its command to `_OPERATIONS` in `src/evermatter/read_door_serve.py`. A new form of an operation goes into the module of that operation.
- **A rule that Python also has** gets a comment that names it, as `edit.apply_section_edit`, or as (`edit`) for a whole file. A pull request that changes that Python module then builds the engine, so the comparison with Python finds a rule that the engine does not follow yet. Folders that serve only a recall or a search are left out.
- **A constant that Python also has** gets a doc comment that starts with `module.NAME`. `tests/test_read_engine_literals.py` then holds the two equal.

## What must go back to Python

Return a `Reason` when the engine cannot prove that its reply is Python's: an argument or a field that it does not render, an index behind the store, a deletion or an access rule that it does not decide, any caller but the owner. Never guess, leave a part out or answer an error. The caller loses only time by a refusal, but keeps a wrong reply. Use the most exact reason, because the reasons say what to port next.

A panic ends the whole process and every read in it. Return a `Reason` for data that a store, a file or a frame can hold. Keep `expect` for what the lines above it prove, and write that proof as its message.

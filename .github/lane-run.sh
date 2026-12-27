export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
# The whole text of a red step stays in the log, which is sealed.
step() { local name=$1; shift; "$@" > $T/$name.txt 2>&1; local code=$?; echo "$name exit $code, at $SECONDS s"
  grep -aE "^FAILED|^ERROR|^SKIPPED| passed| failed|^test result" $T/$name.txt | cut -c1-400 | sort -u | head -60
  [ $code = 0 ] || { RED="$RED $name"; echo "---- $name"; tail -500 $T/$name.txt | cut -c1-700; echo "---- end of $name"; }; }
tested() { TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -q --timeout=1500 --tb=short -rfs "$@"; }
native() { tested -p conftest "$@"; }
if ! cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then grep -aE -A25 "^(error|warning)" $T/build.txt | head -500; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; fi
echo "built at $SECONDS s"
# These two need no model, and tests/test_face_scan.py takes a runtime without a picture decoder for a whole one.
step doors tested tests/test_read_door_*.py tests/test_read_engine_*.py tests/test_face_*.py tests/test_unattended_install.py -n 4
step guards tested $(grep -v '^#' tests/pr_guard_modules.txt) -n 4
# As ci.yml does it: the vector comparison builds its small encoders with onnx, at the version that the lock names.
{ uv sync --frozen --extra embeddings-onnx && uv export --frozen --extra embeddings --no-hashes --no-emit-project > $T/locked.txt \
  && uv pip install onnx --constraints $T/locked.txt; } > $T/sync.txt 2>&1 || { tail -30 $T/sync.txt; echo "RED: NO ONNX, THE RUN ENDS HERE"; exit 1; }
step recalls native native/test_recall_*.py -n 4
step reviews native native/test_review_*.py native/test_recheck_*.py -n 4
step reads native native/test_read_page_parity.py native/test_cited_by_parity.py native/test_title_parity.py native/test_operand_proof.py native/test_query_records_parity.py native/test_page_links_parity.py native/test_page_roles_parity.py native/test_read_units_parity.py native/test_folded_names_parity.py -n 4
# As ci.yml does it: the files with a whole service of their own run one test after the other.
step service native native/test_read_door_service.py native/test_read_door_recall.py native/test_read_engine_store_swap.py
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN"

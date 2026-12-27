export PYTHONPATH=src:tests:benchmarks EVERMATTER_DISABLE_EMBEDDINGS=1
export XDG_STATE_HOME="$T/state" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR="$T"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
new="tests/test_late_steps_take_nothing_back.py tests/test_unknown_commit_keeps_files.py tests/test_committed_save_keeps_its_answer.py"
worst=0
step() {  # step NAME SECONDS COMMAND...
    local name=$1 seconds=$2 code; shift 2
    echo "=== $name $(date +%T)"
    timeout -k 20 "$seconds" "$@"; code=$?
    echo "EXIT $name $code"
    [ "$code" = 0 ] || worst=1
}
tests() {
    local name=$1 seconds=$2; shift 2
    step "$name" "$seconds" python -m pytest -q -rfEs --tb=short -n 4 "$@"
}
tests new 1200 $new
tests folder 600 tests/test_vault_store_lifecycle_writers.py -k "brings_its_parts_back"
kept=$worst

echo "=== the same tests with each condition taken out"
python - <<'PY'
import pathlib
import re

root = pathlib.Path("src/evermatter")


def drop(name, *pairs):
    file = root / name
    text = file.read_text("utf-8")
    for old, new, count in pairs:
        assert text.count(old) == count, (name, old, text.count(old))
        text = text.replace(old, new)
    file.write_text(text, "utf-8")


both = "except (Exception, request_budget.ReadBudgetExhausted):"
drop("move_file.py", ("child_committed.is_set() or ", "", 2))
drop("structured_files.py", ("published.is_set() or ", "", 1))
drop("vault_store/binaries.py", ("moved.committed or ", "", 1), ("    except CommitUnconfirmed:", "    except ZeroDivisionError:", 1))
drop("vault_store/governed.py", ("    except CommitUnconfirmed:", "    except ZeroDivisionError:", 1))
drop("vault_store/importer.py", ("            except CommitUnconfirmed:", "            except ZeroDivisionError:", 1))
drop("vault_store/batch.py", ("if not (in_store and left.committed):", "if True:", 1), (both, "except Exception:", 1))
drop("relation_review.py", ("(RelationReviewError, _PostCommitOutcomeUncertain)", "RelationReviewError", 1))
drop("collection_store/connection.py", ("if not isinstance(error, DBAPIError):\n", "if not isinstance(error, DBAPIError):\n                        raise\n", 1))
file = root / "writer_lease.py"
text = file.read_text("utf-8")
text, count = re.subn(r"except \(Exception, request_budget\.ReadBudgetExhausted\):  # noqa: BLE001 - the (canonical )?terminal is", "except Exception:  # noqa: BLE001 - the terminal is", text)
assert count == 2, count
file.write_text(text, "utf-8")
PY
tests without 1200 $new
tests folderwithout 600 tests/test_vault_store_lifecycle_writers.py -k "brings_its_parts_back"
git checkout -q HEAD -- src
git status --short | head
worst=$kept

tests modules 2700 \
    tests/test_vault_store_*.py tests/test_collection_store_*.py tests/test_vault.py tests/test_transactional_writes.py \
    tests/test_graph_resolver_epoch.py tests/test_structured_file_migration.py tests/test_relation_review*.py \
    tests/test_vault_folder_portability.py tests/test_media_publication_batch.py tests/test_batch_payload_custody.py \
    tests/test_resumable_source_commit_witness.py tests/test_writer_lease.py tests/test_reserved_admin_paths.py \
    tests/test_kind_changing_move.py tests/test_pooled_move_trash.py tests/test_reclassify_source.py \
    tests/test_semantic_lifecycle_writers.py tests/test_private_vocabulary_instances.py tests/test_pooled_store_mode.py
tests guards 900 $(grep '^tests/' tests/pr_guard_modules.txt)
version=$(sed -n 's/^ *RUFF_VERSION: *"\{0,1\}\([0-9.]*\)"\{0,1\}.*/\1/p' .github/workflows/ci.yml | head -1)
step ruff 120 uvx --from "ruff${version:+==$version}" ruff check $(git diff --name-only HEAD^ HEAD -- '*.py')
step gate 600 python scripts/validate-public-artifacts.py --repository
exit "$worst"

set -uo pipefail
cd "$W"
export PYTHONPATH=src XDG_STATE_HOME=$T/xdg EXOMEM_STATE_ROOT=$T/es EVERMATTER_STATE_ROOT=$T/ev EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
mkdir -p $T/xdg $T/es $T/ev
python -m pytest -q -vv --tb=short -rfE -n 4 --dist loadfile tests/test_write_intake.py tests/test_write_intake_capacity.py tests/test_write_intake_confirmation.py tests/test_write_intake_create_target.py tests/test_write_intake_files.py tests/test_write_intake_guards.py tests/test_write_intake_late_settle.py tests/test_write_intake_notice.py tests/test_write_intake_page_identity.py tests/test_write_intake_pins.py tests/test_write_intake_redeem.py tests/test_write_intake_relation.py tests/test_write_intake_settle.py tests/test_write_intake_source_outcome.py tests/test_write_intake_supersede.py tests/test_write_intake_sweep.py tests/test_write_intake_turns.py tests/test_vault_store_served.py tests/test_semantic_contract.py tests/test_save_answer_budget.py tests/test_save_answer_receipt.py tests/test_write_no_loss.py tests/test_write_no_loss_late.py tests/test_write_no_loss_unknown.py tests/test_operation_entries.py tests/test_cloud_kept_save.py > $T/out 2>&1
grep '^FAILED\|^ERROR' $T/out | cut -c1-240
tail -1 $T/out
echo "== OUT"
awk '/= FAILURES =/{f=1}/short test summary/{f=0}f' $T/out | cut -c1-900 | head -3000

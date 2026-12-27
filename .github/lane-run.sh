set -uo pipefail
cd "$W"
export PYTHONPATH=src XDG_STATE_HOME=$T/xdg EXOMEM_STATE_ROOT=$T/es EVERMATTER_STATE_ROOT=$T/ev EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
mkdir -p $T/xdg $T/es $T/ev
python -m pytest -q -vv --tb=short -rfE -n 4 --dist loadfile tests/test_write_intake*.py tests/test_observe_memory.py tests/test_note.py tests/test_operation_entries.py tests/test_save_answer_receipt.py tests/test_vault_store_redeem.py tests/test_episode_memory_command.py tests/test_refused_call_reading.py tests/test_collection_store_writer.py tests/test_vault_store_relationships.py tests/test_automatic_collection.py tests/test_vault_backup.py tests/test_dismissal_guidance_places.py tests/test_service_upgrade.py tests/test_write_no_loss.py tests/test_read_door_shadow.py tests/test_recall_reply_fits.py > $T/out 2>&1
grep '^FAILED\|^ERROR' $T/out | cut -c1-240
tail -1 $T/out
python -m pytest -q --tb=short tests/test_service_upgrade.py -k local_wheel 2>&1 | tail -30
echo "== OUT"
awk '/= FAILURES =/{f=1}/short test summary/{f=0}f' $T/out | cut -c1-900 | head -3000

set -uo pipefail
cd "$W"
export PYTHONPATH=src XDG_STATE_HOME=$T/xdg EXOMEM_STATE_ROOT=$T/es EVERMATTER_STATE_ROOT=$T/ev EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
mkdir -p $T/xdg $T/es $T/ev
python -m pytest -q -vv --tb=short -rfE -n 4 --dist loadfile tests/test_write_intake*.py tests/test_cloud_kept_save.py tests/test_save_answer*.py tests/test_due_*.py tests/test_every_reading_mode_and_a_closed_folder.py tests/test_large_collections_store_mode.py tests/test_pending_catalogue_current.py tests/test_read_door*.py tests/test_vault_store_admission_batches.py tests/test_vault_store_embeddings.py tests/test_dismissal_guidance_places.py tests/test_recall_reply_fits.py tests/test_write_no_loss*.py tests/test_record_memory_command.py > $T/out 2>&1
grep '^FAILED\|^ERROR' $T/out | cut -c1-240
tail -1 $T/out
echo "== OUT"
awk '/= FAILURES =/{f=1}/short test summary/{f=0}f' $T/out | cut -c1-900 | head -3000

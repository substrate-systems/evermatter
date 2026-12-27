set -uo pipefail
cd "$W"
export PYTHONPATH=src XDG_STATE_HOME=$T/xdg EXOMEM_STATE_ROOT=$T/es EVERMATTER_STATE_ROOT=$T/ev EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
mkdir -p $T/xdg $T/es $T/ev
python -m pytest -q --tb=short -rfE -n 4 --dist loadfile tests/test_write_intake*.py tests/test_observe_memory.py tests/test_note.py tests/test_replace.py tests/test_operation_entries.py tests/test_collection_store_writer.py tests/test_collection_store_writer_regressions.py tests/test_save_answer_budget.py tests/test_save_answer_receipt.py tests/test_vault_store_redeem.py tests/test_episode_memory_command.py tests/test_semantic_creation_writers.py tests/test_batch_payload_custody.py 2>&1 | tail -160 | cut -c1-230

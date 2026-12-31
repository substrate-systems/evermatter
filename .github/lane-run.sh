cd "$W"
python -m pytest -q --tb=short -p no:cacheprovider -n 4 --timeout 600 \
  tests/test_voice_prints.py tests/test_request_latency_contract.py \
  tests/test_first_surfaced_ledger.py tests/test_epistemic_review_queues.py tests/test_attention.py 2>&1 | tail -60

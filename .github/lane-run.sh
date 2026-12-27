cd "$W"
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 tests/test_speaker_links.py tests/test_voice_prints.py tests/test_media_jobs.py tests/test_media_worker.py tests/test_media_publication_batch.py tests/test_media_result_staleness.py tests/test_enroll_from_recording.py tests/test_diarize_named.py tests/test_ocr_confidence.py 2>&1 | tail -60
echo "== without the repair"
git checkout -q HEAD^ -- src
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 tests/test_speaker_links.py tests/test_voice_prints.py 2>&1 | grep -E "^(FAILED|ERROR)|passed|failed" | cut -c1-200

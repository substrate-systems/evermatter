cd "$W"
uv sync --frozen -q --all-extras 2>/dev/null || true
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 tests/test_link_acquisition_media_text.py tests/test_link_acquisition.py tests/test_media_previews.py tests/test_media_openers.py tests/test_upload_endpoint.py tests/test_page_text.py 2>&1 | tail -40
echo "== the race, eight rounds"
for i in 1 2 3 4 5 6 7 8; do python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 tests/test_link_acquisition_media_text.py -k "right_after_the_job_closed" 2>&1 | tail -1; done
echo "== without the repair"
git checkout -q HEAD^ -- src
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 tests/test_link_acquisition_media_text.py tests/test_media_previews.py -k "right_after_the_job_closed or cut_short or waits_for_the_picture" 2>&1 | grep -E "^(FAILED|ERROR)|passed|failed" | cut -c1-200

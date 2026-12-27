set -o pipefail
cd "$W"
python -m pytest -q -n 4 --tb=line -rfE -p no:cacheprovider --timeout 300 tests/test_activate_context_surface.py tests/test_connector_profiles.py tests/test_dismissal_guidance_places.py tests/test_recall_reply_fits.py tests/test_recall_reply_fits_real.py  tests/test_every_reading_mode_and_a_closed_folder.py tests/test_pending_catalogue_current.py 2>&1 | grep -E "^(FAILED|ERROR|E  )|passed|failed" | cut -c1-400

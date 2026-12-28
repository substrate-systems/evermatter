#!/usr/bin/env bash
set -uo pipefail
cd "${W:?the checkout}"
export PYTHONPATH="$W/src${PYTHONPATH:+:$PYTHONPATH}"
uv pip install -q "pillow>=13" "av>=11,<19"
mapfile -t GUARDS < <(grep -E '^tests/' tests/pr_guard_modules.txt)
mapfile -t M < <(printf "%s\n" tests/test_video_speech.py tests/test_link_acquisition.py tests/test_link_acquisition_media_text.py tests/test_media_previews.py tests/test_install_parity.py tests/test_video_frames.py tests/test_cloud_video_frames.py tests/test_audio_read.py \
  tests/test_access_doors.py tests/test_access_read_paths.py tests/test_closed_folders_in_replies.py tests/test_mcp_schema_fidelity.py \
  tests/test_tool_surface_contract.py "${GUARDS[@]}" | sort -u)
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 -rfEs "${M[@]}"
code=$?
python -m pytest -q -p no:cacheprovider --timeout 600 -rfEs -m frame_codecs tests/test_video_frames.py tests/test_audio_read.py || code=1
python scripts/validate-public-artifacts.py --repository | tail -2
exit $code

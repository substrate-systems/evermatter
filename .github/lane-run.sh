#!/usr/bin/env bash
set -uo pipefail
cd "${W:?the checkout}"
export PYTHONPATH="$W/src${PYTHONPATH:+:$PYTHONPATH}"
uv pip install -q "pillow>=13" "av>=11,<19"
python -m pytest -q -p no:cacheprovider --timeout 600 -rfEs tests/test_video_speech.py

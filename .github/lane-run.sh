export PYTHONPATH=src:tests:benchmarks:native EVERMATTER_DISABLE_EMBEDDINGS=1
export XDG_STATE_HOME="$T/state" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR="$T"
python -m pytest -vv -rfs --tb=short tests/test_save_settlement.py

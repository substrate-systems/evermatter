export PYTHONPATH=src:benchmarks:tests:native EVERMATTER_DISABLE_EMBEDDINGS=1
python -m pytest -q --tb=short tests/test_write_conformance.py -k "delayed_title_build or filesystem_inode"

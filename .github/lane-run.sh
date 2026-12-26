cd "$W"; export PYTHONPATH=src
timeout 2000 python -m pytest -q -p no:cacheprovider -n 4 --timeout 900 tests/test_source_removal.py tests/test_every_reading_mode_and_a_closed_folder.py > $T/p.txt 2>&1; echo "pytest exit $?"; grep -E "^(FAILED|ERROR|>)|^E  " $T/p.txt | cut -c1-500 | head -40; tail -3 $T/p.txt | cut -c1-300

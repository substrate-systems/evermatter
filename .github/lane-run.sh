set -e
python -m pytest -q -p no:cacheprovider -n 4 tests/test_graph_value_benchmark.py tests/test_working_set_heat.py tests/test_access_doors.py::test_every_declared_path_argument_has_a_call_or_a_reason --timeout=900

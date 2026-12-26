echo GREEN
rc=0; python -m pytest -q -n 4 --timeout=600 -rf --tb=short -p no:cacheprovider tests/test_graph_deferred_queue.py tests/test_graph_resolver_epoch.py tests/test_graph_behind_publication.py tests/test_graph_rebuild_availability.py tests/test_graph_repair_coalescing.py tests/test_graph_handoff_convergence.py tests/test_graph_post_handoff_writes.py tests/test_bounded_graph_join.py tests/test_context_catalogue.py tests/test_dreamer_no_side_effects.py tests/test_dreamer_write_coexistence.py tests/test_epistemic_graph_freshness.py tests/test_first_graph_without_a_save.py tests/test_first_graph_store_mode.py tests/test_graph_drain.py tests/test_graph_unavailability_debt.py tests/test_graph_replay_currency.py || rc=1
echo "RED: new tests on the code before the correction"
git checkout -q 27dcce21126008de3290cee6aa87d7ddfc64b25b -- src || echo "RED no checkout"
python -m pytest -q -n 4 --timeout=600 -rf --tb=no -p no:cacheprovider tests/test_first_graph_without_a_save.py
exit $rc

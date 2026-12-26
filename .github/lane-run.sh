cd "$W"
export EVERMATTER_DISABLE_CLIP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_READERS_DRILL_PAGES=20000 EVERMATTER_ADMISSION_DRILL_LINKS=10000 EVERMATTER_ADMISSION_DRILL_REPEATS=3 EVERMATTER_ADMISSION_DRILL_UNITS=5
export EVERMATTER_ADMISSION_DRILL_OPERATIONS=participants,find,unit_find,recall_context EVERMATTER_ADMISSION_DRILL_ASSERT_BUDGETS= EVERMATTER_ADMISSION_DRILL_TIMEOUT_SECONDS=10200 EVERMATTER_ADMISSION_DRILL_REPORT=$T/head.json
python -m pytest tests/test_vault_store_graph_readers.py -k restricted_admission_drill -p no:randomly -p no:xdist -q > $T/drill.log 2>&1
first=$?
tail -3 $T/drill.log | cut -c1-300
export EVERMATTER_DRILL_REPORT=$T/head.json EVERMATTER_DRILL_BASE_REPORT=
python -m pytest tests/test_vault_store_graph_readers.py -k store_load_drill_acceptance -p no:randomly -p no:xdist -q > $T/judge.log 2>&1
second=$?
grep -E '^E  | passed| failed|^FAILED' $T/judge.log | cut -c1-400 | head -40
echo H4sICDLDLmsCA2JhcnMyLnB5AG2S0W6jMBBF3/mKqSUkW0vcrbT7kqpfglBlsEmcGBt5DGlV9d87BkfdlcoTM9wZ33uMneYQE1ww+AbwHasIL1slXVCah9l4Tm2p4mltnzohnmGO1ifOzgETayDKk7lX+WtP87Fl/aKpj6x7hoE6fcsG49xWx3BDan18VmOIcG1gBethkDaZCbk4VkDP7RwaCDN5SqS9SpydpWMemdgXSDRJm1EtLnFexKKBthNSzWRac46JVgtRhdXkUO0VfjwP7AgrGVaRdaC8zgVNaDskajy8AAs9mrgafbjZdLb+sEmrgiEaNZyNJhKUMREmk17vva6BErsBRyAHcsgumUzW4zLxPgTH76eLzWBxtyq3GLKXR3KCsiK/UqYs/Cf2GBYyTnMbmv9AFps1Qo1HYFB/z8EvoK1MXoL1u0Ifal3jJkIZzezUYDgbbaRbUGMijnmAifb49IfCkfH57+/XCdleTOqtFIwVrN8kyR3/ESWpF7//L8RFgHFogD3UOvtY849jnfWnbfOOCMsdbrGJxhexPSwXxQIAAA== | base64 -d | gzip -d > $T/bars.py
python $T/bars.py $T/head.json | cut -c1-330
exit $((first + second))

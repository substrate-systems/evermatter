cd "$W"
export XDG_STATE_HOME="$T/state"
new="tests/test_references_by_view.py -k hidden_path_as_its_title"
import="tests/test_root_unique_names.py -k title_hides_something"
echo "== repaired: the new cases and the import"
python -m pytest -q -p no:cacheprovider --timeout 300 --tb=short $new 2>&1 | tail -15
python -m pytest -q -p no:cacheprovider --timeout 300 --tb=short $import 2>&1 | tail -5
echo "== repaired: whole files"
python -m pytest -q -p no:cacheprovider --timeout 300 -n 4 --tb=short tests/test_references_by_view.py tests/test_root_unique_names.py tests/test_normalize_wikilink.py tests/test_names_from_hidden_text.py tests/test_no_answer_confirms_a_guess.py tests/test_import_by_view.py tests/test_hidden_parents.py tests/test_derived_identifier_egress.py 2>&1 | tail -15
echo "== the title step back in the check"
sed -i 's/titles, suffixed_titles=False/titles, suffixed_titles=True/' src/evermatter/governance/egress.py
git diff --stat | cat
python -m pytest -q -p no:cacheprovider --timeout 300 --tb=line $new 2>&1 | tail -15
python -m pytest -q -p no:cacheprovider --timeout 300 --tb=line $import 2>&1 | tail -5

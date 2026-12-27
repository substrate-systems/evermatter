set -uo pipefail
cd "$W"
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 -rfE --tb=short tests/test_notes_mail_exports.py tests/test_source_corrections.py

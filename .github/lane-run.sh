cd "$W"
M="tests/test_public_page_reads.py tests/test_public_page_reads_script.py tests/test_public_page_text.py"
python -m pytest -q -p no:cacheprovider $M 2>&1 | tail -60
python -m pytest -q -p no:cacheprovider tests/test_ci_reliability_contract.py tests/test_ci_reruns.py tests/test_uv_lock_policy.py tests/test_scaffold_no_leak.py tests/test_repository_docs_reads.py tests/test_lazy_imports.py tests/test_subprocess_text_encoding.py tests/test_agent_text_plain.py tests/test_link_providers.py tests/test_vocabulary_workflow.py tests/test_timing_assertion_hygiene.py 2>&1 | tail -30
ls tests | grep -i vocab
python -m pytest -q -p no:cacheprovider $(ls tests/test_vocab*.py) 2>&1 | tail -15
R=src/evermatter/public_page_text.py; S=scripts/public_page_reads.py; F=src/evermatter/public_page_reads.py
broken() {  # NAME FILE FROM TO
  cp "$2" "$T/keep"
  python - "$2" "$3" "$4" <<'P'
import sys
path, old, new = sys.argv[1:]
text = open(path).read()
assert text.count(old) >= 1, old
open(path, "w").write(text.replace(old, new, 1))
P
  echo "== broken on purpose: $1"
  python -m pytest -q -p no:cacheprovider $M 2>&1 | grep -E "^FAILED|passed|failed" | cut -c1-170 | tail -6
  cp "$T/keep" "$2"
}
broken "a cut without a mark" $R '[... cut, {whole}]' ''
broken "replies not walked" $R 'yield from self._answers(self._replies(answer)' 'yield from self._answers([]'
broken "items without a limit" $R 'ITEM_CHARS = 1_600' 'ITEM_CHARS = 99_000'
broken "tokens shown whole" $R 'len(text) <= VALUE_CHARS or' 'True or'
broken "signature without a time" $R ' and any(map(_is_time, values))' ''
broken "wrapper counted again" $R ' and not any(id(inner) in taken for inner in one.values())' ''
broken "changed price stays open" $S '"state": "closed", "reason": PRICE_CHANGED' '"reason": PRICE_CHANGED'
broken "new option stays open" $S 'options[key]["closed"] = NOT_REVIEWED' 'pass'
broken "closed reads found" $F 'not read.open or site' 'site'
uvx --from actionlint-py==1.7.7.23 actionlint .github/workflows/public-page-reads.yml && echo actionlint clean

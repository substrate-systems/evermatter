set -u
python -V
new=tests/test_save_answer_budget.py::test_a_save_refused_at_once_during_warm_up_keeps_its_input_for_the_rest_of_the_budget
edit=tests/test_save_answer_budget.py::test_a_page_edit_refused_at_once_during_warm_up_can_be_redeemed
echo "== before the repair: the new test on the sources of the public commit"
git show HEAD^:src/evermatter/save_answer.py > "$T/save_answer.py"
git show HEAD^:src/evermatter/write_intake_kept.py > "$T/write_intake_kept.py"
mkdir "$T/new"
cp src/evermatter/save_answer.py src/evermatter/write_intake_kept.py "$T/new/"
cp "$T/save_answer.py" "$T/write_intake_kept.py" src/evermatter/
python -m pytest -q -p no:cacheprovider "$new" "$edit" 2>&1 | tail -25
cp "$T/new/save_answer.py" "$T/new/write_intake_kept.py" src/evermatter/
echo "== after the repair: the new test, then the modules that cover the kept write and the answer budget"
python -m pytest -q -p no:cacheprovider "$new" "$edit" 2>&1 | tail -5
python -m pytest -q -p no:cacheprovider -n 4 tests/test_save_answer_budget.py tests/test_cloud_kept_save.py tests/test_plain_write_outcomes.py tests/test_write_no_loss.py tests/test_write_no_loss_unknown.py tests/test_write_intake.py tests/test_write_intake_files.py tests/test_write_intake_guards.py tests/test_write_intake_late_settle.py tests/test_write_intake_notice.py tests/test_write_intake_redeem.py tests/test_write_intake_settle.py tests/test_write_intake_supersede.py tests/test_write_intake_sweep.py 2>&1 | tail -25

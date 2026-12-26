cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
bash scripts/ci-install-restic.sh || echo "restic step failed"
export PATH="$RUNNER_TEMP/restic:$PATH"; command -v restic || true
state() { python - <<'P'
import hashlib, importlib.metadata as m, pathlib
d = m.distribution("sqlalchemy"); p = pathlib.Path(d.locate_file("sqlalchemy"))
h = hashlib.sha256()
for f in sorted(p.rglob("*.py")): h.update(f.read_bytes())
print("== ENVIRONMENT sqlalchemy", d.version, h.hexdigest()[:12], "EQUALITY" in (p / "sql/operators.py").read_text())
P
}
state
python -m pytest -q -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv tests/test_vault_store_default_migration.py tests/test_vault_backup.py tests/test_unattended_install.py tests/test_service_manager.py tests/test_init.py tests/test_init_root.py tests/test_setup_wizard.py tests/test_managed_service_e2e.py tests/test_standby_promotion.py tests/test_source_erasure_policy.py tests/test_vault_store_migration.py tests/test_vault_store_mode.py tests/test_cell_store.py tests/test_setting_names_in_step.py tests/test_scaffold_no_leak.py tests/test_lazy_imports.py tests/test_repository_docs_reads.py tests/test_preferred_command_names.py > $T/run.log 2>&1; R=$?
echo "== FIRST PART"; grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/run.log | cut -c1-400 | tail -60
state
for m in unattended_recovery upgrade_guard upgrade_second_service service_upgrade platform_upgrade managed_install_rehearsal deploy_restart_gate install_name_move install_names service_installers service_python backup_vault_check container_distribution; do
  timeout 600 python -m pytest -q --timeout 300 --basetemp /tmp/nv_$m tests/test_$m.py > $T/$m.log 2>&1 || R=1
  echo "== $m"; grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/$m.log | cut -c1-300 | tail -12; state
done
exit $R

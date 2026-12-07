"""Legacy-name compatibility: kb_mcp imports and KB_MCP_* env vars keep working."""

from __future__ import annotations

import os
import subprocess
import sys
import warnings

import pytest

from evermatter import env_compat


@pytest.fixture(autouse=True)
def _isolated_settings():
    """Promotion writes `os.environ`: remove the names it creates for these probes."""
    yield
    for name in [name for name in os.environ if "_RENAME_PROBE" in name]:
        os.environ.pop(name)


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = "src" + os.pathsep + env.get("PYTHONPATH", "")
    return env


def test_kb_mcp_alias_is_the_same_module_object() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import kb_mcp.find

        import evermatter.find
    assert kb_mcp.find is evermatter.find  # single module state, not a re-import
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        from evermatter import embeddings as canonical
        from kb_mcp import embeddings as legacy
    assert legacy is canonical


def test_kb_mcp_import_warns_deprecation() -> None:
    # First import must fire the warning — guarantee "first" via a subprocess.
    out = subprocess.run(
        [sys.executable, "-W", "always::DeprecationWarning", "-c", "import kb_mcp"],
        capture_output=True, text=True, env=_subprocess_env(), timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert "renamed to 'evermatter'" in out.stderr


def test_python_dash_m_kb_mcp_still_runs() -> None:
    out = subprocess.run(
        [sys.executable, "-m", "kb_mcp", "--help"],
        capture_output=True, text=True, env=_subprocess_env(), timeout=120,
    )
    assert out.returncode == 0, out.stderr


def test_promote_legacy_fills_unset_canonical(monkeypatch) -> None:
    monkeypatch.delenv("EVERMATTER_RENAME_PROBE", raising=False)
    monkeypatch.setenv("KB_MCP_RENAME_PROBE", "legacy-value")

    promoted = env_compat.promote_legacy()

    assert "EVERMATTER_RENAME_PROBE" in promoted
    assert os.environ["EVERMATTER_RENAME_PROBE"] == "legacy-value"


def test_promote_legacy_never_clobbers_explicit_new_name(monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_RENAME_PROBE2", "new-wins")
    monkeypatch.setenv("KB_MCP_RENAME_PROBE2", "legacy-loses")

    env_compat.promote_legacy()

    assert os.environ["EVERMATTER_RENAME_PROBE2"] == "new-wins"


def test_dotenv_legacy_vars_promoted_at_server_build(vault, monkeypatch) -> None:
    """A pre-rename .env (KB_MCP_* keys) loads inside build_server, after the
    import-time promotion — the post-dotenv re-promotion must cover it."""
    from evermatter import server as server_mod

    monkeypatch.delenv("EVERMATTER_VAULT_PATH", raising=False)
    monkeypatch.delenv("KB_MCP_VAULT_PATH", raising=False)

    def fake_load_dotenv(*args, **kwargs):
        os.environ["KB_MCP_VAULT_PATH"] = str(vault)  # what an old .env supplies

    monkeypatch.setattr(server_mod, "load_dotenv", fake_load_dotenv)
    try:
        srv = server_mod.build_server(require_auth=False)
        assert srv is not None
        assert os.environ["EVERMATTER_VAULT_PATH"] == str(vault)
    finally:
        os.environ.pop("EVERMATTER_VAULT_PATH", None)
        os.environ.pop("KB_MCP_VAULT_PATH", None)


def test_legacy_env_reaches_a_real_reader(monkeypatch) -> None:
    from evermatter import embeddings

    monkeypatch.delenv("EVERMATTER_VIDEO_SCENE_FRAMES", raising=False)
    monkeypatch.delenv("KB_MCP_VIDEO_SCENE_FRAMES", raising=False)
    assert not embeddings.scene_frames_enabled()
    monkeypatch.setenv("KB_MCP_VIDEO_SCENE_FRAMES", "1")  # old-style .env
    try:
        env_compat.promote_legacy()  # what any late env loading would call
        assert embeddings.scene_frames_enabled()
    finally:
        os.environ.pop("EVERMATTER_VIDEO_SCENE_FRAMES", None)


def test_exomem_prefix_alone_fills_the_canonical_name_and_leaves_no_alias(monkeypatch) -> None:
    monkeypatch.delenv("EVERMATTER_RENAME_PROBE3", raising=False)
    monkeypatch.setenv("EXOMEM_RENAME_PROBE3", "product-value")

    promoted = env_compat.promote_legacy()

    assert "EVERMATTER_RENAME_PROBE3" in promoted
    assert os.environ["EVERMATTER_RENAME_PROBE3"] == "product-value"
    assert "EXOMEM_RENAME_PROBE3" not in os.environ


def test_exomem_prefix_beats_the_legacy_prefix(monkeypatch) -> None:
    monkeypatch.delenv("EVERMATTER_RENAME_PROBE4", raising=False)
    monkeypatch.setenv("EXOMEM_RENAME_PROBE4", "product-value")
    monkeypatch.setenv("KB_MCP_RENAME_PROBE4", "legacy-value")

    env_compat.promote_legacy()

    assert os.environ["EVERMATTER_RENAME_PROBE4"] == "product-value"


def test_a_later_write_of_the_internal_name_wins_and_a_child_process_sees_one_name(
    monkeypatch,
) -> None:
    # The failure: an alias left in the environment beats a value that code writes after import,
    # or a child process inherits two names for one setting and picks the wrong one.
    monkeypatch.delenv("EVERMATTER_RENAME_PROBE8", raising=False)
    monkeypatch.setenv("EXOMEM_RENAME_PROBE8", "from-alias")
    env_compat.promote_legacy()
    os.environ["EVERMATTER_RENAME_PROBE8"] = "written-later"
    env_compat.promote_legacy()  # a later loader maps the environment again

    child = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os; print(sorted((k, v) for k, v in os.environ.items() if k.endswith('RENAME_PROBE8')))",
        ],
        capture_output=True, text=True, timeout=60, check=True,
    )

    assert child.stdout.strip() == "[('EVERMATTER_RENAME_PROBE8', 'written-later')]"


def test_a_conflict_in_a_non_placement_setting_warns_naming_both_variables_and_evermatter_wins(
    monkeypatch, caplog
) -> None:
    monkeypatch.setenv("EVERMATTER_RENAME_PROBE5", "explicit-secret")
    monkeypatch.setenv("EXOMEM_RENAME_PROBE5", "alias-secret")

    with caplog.at_level("WARNING", logger=env_compat.log.name):
        env_compat.promote_legacy()
        env_compat.promote_legacy()  # a later loader maps the same environment again

    assert os.environ["EVERMATTER_RENAME_PROBE5"] == "explicit-secret"
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelname == "WARNING" and "RENAME_PROBE5" in record.getMessage()
    ]
    assert len(warnings) == 1
    assert "EVERMATTER_RENAME_PROBE5" in warnings[0] and "EXOMEM_RENAME_PROBE5" in warnings[0]
    assert "explicit-secret" not in warnings[0] and "alias-secret" not in warnings[0]


def test_a_conflict_in_a_placement_setting_refuses_the_command_with_exit_code_2(tmp_path) -> None:
    # The failure: the CLI acts on the wrong vault because two names disagree about where it is.
    env = _subprocess_env()
    env["EVERMATTER_VAULT_PATH"] = str(tmp_path / "explicit-vault")
    env["EXOMEM_VAULT_PATH"] = str(tmp_path / "alias-vault")

    out = subprocess.run(
        [sys.executable, "-m", "evermatter", "doctor"],
        capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120,
    )

    assert out.returncode == 2, out.stderr
    assert "EXOMEM_VAULT_PATH" in out.stderr and "EVERMATTER_VAULT_PATH" in out.stderr
    assert "explicit-vault" not in out.stderr and "alias-vault" not in out.stderr


def test_a_dotenv_that_sets_only_exomem_gives_the_canonical_name(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("EVERMATTER_RENAME_PROBE9", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("EXOMEM_RENAME_PROBE9=dotenv-value\n", encoding="utf-8")

    env_compat.load_dotenv(env_file)

    assert os.environ["EVERMATTER_RENAME_PROBE9"] == "dotenv-value"
    assert "EXOMEM_RENAME_PROBE9" not in os.environ


def test_a_dotenv_that_sets_both_prefixes_keeps_its_own_evermatter_value(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.delenv("EVERMATTER_RENAME_PROBE6", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "EXOMEM_RENAME_PROBE6=alias-value\nEVERMATTER_RENAME_PROBE6=explicit-value\n",
        encoding="utf-8",
    )

    env_compat.load_dotenv(env_file, override=True)

    assert os.environ["EVERMATTER_RENAME_PROBE6"] == "explicit-value"


def test_a_dotenv_that_sets_only_exomem_beats_an_exported_value_like_its_own_evermatter_line(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("EVERMATTER_RENAME_PROBE7", "exported-value")
    env_file = tmp_path / ".env"
    env_file.write_text("EXOMEM_RENAME_PROBE7=dotenv-value\n", encoding="utf-8")

    env_compat.load_dotenv(env_file, override=True)

    assert os.environ["EVERMATTER_RENAME_PROBE7"] == "dotenv-value"


def test_a_dotenv_that_disagrees_with_itself_about_a_placement_setting_is_refused(tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "EXOMEM_STATE_ROOT=/alias-root\nEVERMATTER_STATE_ROOT=/explicit-root\n", encoding="utf-8"
    )

    with pytest.raises(env_compat.SettingsConflict) as refused:
        env_compat.load_dotenv(env_file)

    assert "EXOMEM_STATE_ROOT" in str(refused.value) and "EVERMATTER_STATE_ROOT" in str(refused.value)
    assert "alias-root" not in str(refused.value) and "explicit-root" not in str(refused.value)


def _run_module(tmp_path, module_arguments: list[str], **conflict) -> subprocess.CompletedProcess[str]:
    env = _subprocess_env()
    env.update(conflict)
    return subprocess.run(
        [sys.executable, "-m", *module_arguments],
        capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120,
    )


@pytest.mark.parametrize(
    "module_arguments",
    [
        # Port 0 asks the OS for a free port: a regression that starts the supervisor cannot take the default 8765.
        ["evermatter.service_manager", "serve", "--runtime-dir", "managed", "--worker-python", sys.executable,
         "--unit-name", "exomem-probe.service", "--port", "0"],
        ["evermatter.catalogue_prewarm"],
    ],
    ids=["the managed supervisor", "a module run as a job"],
)
def test_a_module_run_as_a_program_refuses_a_placement_conflict_in_its_environment(
    tmp_path, module_arguments
) -> None:
    # The failure: the supervisor and its children run on without a refusal, because only the CLI had one.
    out = _run_module(
        tmp_path, module_arguments,
        EVERMATTER_STATE_ROOT=str(tmp_path / "explicit-root"),
        EXOMEM_STATE_ROOT=str(tmp_path / "alias-root"),
    )

    assert out.returncode == 2, out.stderr
    assert "not run" in out.stderr  # a warning that names both variables and runs on is no refusal
    assert "EXOMEM_STATE_ROOT" in out.stderr and "EVERMATTER_STATE_ROOT" in out.stderr
    assert "explicit-root" not in out.stderr and "alias-root" not in out.stderr


@pytest.mark.parametrize(
    ("orig_argv", "refused"),
    [
        (["python", "-m", "evermatter.catalogue_prewarm"], True),
        (["python", "-m", "exomem.catalogue_prewarm"], True),
        (["python", "-m", "kb_mcp.catalogue_prewarm"], True),
        (["python", "-mexomem.catalogue_prewarm"], True),
        (["python", "-Im", "evermatter.catalogue_prewarm"], True),
        (["python", "-Imexomem.catalogue_prewarm"], True),
        (["python", "-W", "ignore", "-m", "evermatter.catalogue_prewarm"], True),
        (["python", "-m", "evermatter.catalogue_prewarm", "--help"], False),
        (["python", "-m", "evermatter"], False),
        (["python", "-m", "pytest", "evermatter.catalogue_prewarm"], False),
        (["python", "-c", "import evermatter", "-m", "evermatter.catalogue_prewarm"], False),
        (["python", "script.py", "-m", "evermatter.catalogue_prewarm"], False),
    ],
)
def test_the_program_entry_refusal_reads_every_way_the_interpreter_takes_a_module(
    orig_argv, refused, monkeypatch
) -> None:
    """The failure: `python -Im exomem.<module>` runs a module past the refusal that `-m` meets."""
    conflict = env_compat.Conflict("EXOMEM_STATE_ROOT", "EVERMATTER_STATE_ROOT")
    monkeypatch.setattr(env_compat, "_process_conflicts", [conflict])

    if refused:
        with pytest.raises(SystemExit) as exit_:
            env_compat.refuse_program_entry_conflicts(orig_argv)
        assert exit_.value.code == 2
    else:
        env_compat.refuse_program_entry_conflicts(orig_argv)


def test_help_runs_under_a_placement_conflict(tmp_path) -> None:
    for module_arguments in (
        ["evermatter", "--help"], ["evermatter.service_manager", "--help"],
        ["exomem", "--help"], ["exomem.service_manager", "--help"],
    ):
        out = _run_module(
            tmp_path, module_arguments,
            EVERMATTER_STATE_ROOT=str(tmp_path / "explicit-root"),
            EXOMEM_STATE_ROOT=str(tmp_path / "alias-root"),
        )

        assert out.returncode == 0, (module_arguments, out.stderr)
        assert "usage:" in out.stdout.lower()


def test_the_credential_hook_finds_a_key_that_service_env_names_with_the_pre_rename_prefix(
    monkeypatch, tmp_path
) -> None:
    from evermatter._hooks import evermatter_local_credentials

    service_env = tmp_path / "service.env"
    service_env.write_text("EXOMEM_REST_API_KEY=synthetic-key\n")
    monkeypatch.delenv("EVERMATTER_REST_API_KEY", raising=False)
    monkeypatch.delenv("EXOMEM_REST_API_KEY", raising=False)
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(service_env))

    assert evermatter_local_credentials.rest_key() == ("synthetic-key", "file")


def test_the_credential_hook_sends_no_key_when_service_env_names_two_different_ones(
    monkeypatch, tmp_path
) -> None:
    from evermatter._hooks import evermatter_local_credentials

    service_env = tmp_path / "service.env"
    service_env.write_text("EXOMEM_REST_API_KEY=alias-key\nEVERMATTER_REST_API_KEY=explicit-key\n")
    monkeypatch.delenv("EVERMATTER_REST_API_KEY", raising=False)
    monkeypatch.delenv("EXOMEM_REST_API_KEY", raising=False)
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(service_env))

    assert evermatter_local_credentials.rest_key() == ("", "")


def test_a_writer_persists_the_canonical_name_and_a_rewrite_reaches_every_spelling() -> None:
    assert env_compat.emitted_name("EXOMEM_VAULT_PATH") == "EVERMATTER_VAULT_PATH"
    assert env_compat.emitted_name("KB_MCP_PORT") == "EVERMATTER_PORT"
    assert env_compat.emitted_name("EVERMATTER_PORT") == "EVERMATTER_PORT"
    assert env_compat.emitted_name("PATH") == "PATH"
    for name in ("EVERMATTER_PORT", "EXOMEM_PORT", "KB_MCP_PORT"):
        assert env_compat.names_for(name) == ("EVERMATTER_PORT", "EXOMEM_PORT", "KB_MCP_PORT")
    assert env_compat.names_for("PATH") == ("PATH",)


def test_the_supervisor_refusal_names_the_two_ways_to_settle_it_and_no_value() -> None:
    """The failure: it said to delete a line, but the supervisor's own environment holds one of the two names."""
    sources = [{"EVERMATTER_STATE_ROOT": "/supervisor-root"}, {"EXOMEM_STATE_ROOT": "/file-root"}]

    with pytest.raises(env_compat.SettingsConflict) as refused:
        env_compat.refuse_placement_conflicts_across(sources, source="the supervisor environment and its files")

    message = str(refused.value)
    assert "EXOMEM_STATE_ROOT and EVERMATTER_STATE_ROOT" in message
    assert "Restart the unit" in message and "change the file so that its value matches" in message
    assert "supervisor-root" not in message and "file-root" not in message


def test_a_measurement_script_clears_every_spelling_of_an_inherited_setting(monkeypatch) -> None:
    """The failure: the scrub listed two prefixes, so an inherited EXOMEM_ setting reached a live writer."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "_records_measurement_env.py"
    spec = importlib.util.spec_from_file_location("records_measurement_env", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The scrub deletes from os.environ, so it runs over a copy: the real environment keeps the
    # settings that the test harness set for every other test in this worker.
    inherited = {name: "live" for name in ("EVERMATTER_INHERITED", "EXOMEM_INHERITED", "KB_MCP_INHERITED")}
    monkeypatch.setattr(os, "environ", {**inherited, "UNRELATED_SETTING": "kept"})

    module.clear_inherited()

    assert os.environ == {"UNRELATED_SETTING": "kept"}


def test_the_exomem_alias_is_the_same_module_object_and_shares_its_state(monkeypatch) -> None:
    import evermatter.find
    import exomem.find

    assert exomem.find is evermatter.find  # single module state, not a re-import
    assert evermatter.find.__spec__.name == "evermatter.find"  # the alias import leaves the real spec alone
    assert evermatter.find.__spec__.parent == evermatter.find.__package__
    from evermatter import embeddings as canonical
    from exomem import embeddings as old_name

    assert old_name is canonical
    monkeypatch.setattr(exomem.find, "_alias_probe", "set-through-the-alias", raising=False)
    assert evermatter.find._alias_probe == "set-through-the-alias"


def test_python_dash_m_exomem_runs_the_same_entry_point_as_evermatter() -> None:
    # The failure: an installed service unit that says `-m exomem` stops starting after the rename.
    runs = {
        module: subprocess.run(
            [sys.executable, "-m", module, "--version"],
            capture_output=True, text=True, env=_subprocess_env(), timeout=120,
        )
        for module in ("exomem", "evermatter")
    }

    assert all(run.returncode == 0 for run in runs.values()), [run.stderr for run in runs.values()]
    assert runs["exomem"].stdout == runs["evermatter"].stdout != ""


def test_the_alias_notice_is_a_log_record_and_never_standard_output() -> None:
    # The failure: a hook's stdout carries data, so a notice printed there corrupts what it returns.
    unconfigured = subprocess.run(
        [sys.executable, "-c", "import exomem"],
        capture_output=True, text=True, env=_subprocess_env(), timeout=120,
    )
    configured = subprocess.run(
        [sys.executable, "-c", "import logging, sys; logging.basicConfig(stream=sys.stderr, level=logging.DEBUG); import exomem"],
        capture_output=True, text=True, env=_subprocess_env(), timeout=120,
    )

    assert unconfigured.returncode == 0 and unconfigured.stdout == ""
    assert "renamed to" not in unconfigured.stderr  # no logging configuration: the line is dropped
    assert configured.stdout == ""
    assert "renamed to 'evermatter'" in configured.stderr


def test_a_service_unit_written_before_the_rename_still_names_its_supervisor(tmp_path) -> None:
    from pathlib import Path

    from evermatter import managed_runtime

    unit = tmp_path / "exomem.service"
    for module in ("exomem", "evermatter"):
        unit.write_text(
            f'[Service]\nExecStart="/venv/bin/python" -I -m {module}.service_manager serve --runtime-dir /srv/runtime\n',
            encoding="utf-8",
        )

        assert managed_runtime.runtime_dir(unit) == Path("/srv/runtime"), module


def test_the_capability_probe_reads_a_launcher_venv_from_before_the_rename() -> None:
    """Catches a probe that asks an earlier launcher venv for `evermatter`: upgrade would route that release as legacy."""
    from pathlib import Path

    from evermatter import managed_stop

    python = os.environ.get("EVERMATTER_TEST_PREVIOUS_SCHEMA_PYTHON")
    if not python:
        pytest.skip("requires the earlier release that CI installs")
    # The installed launcher venv runs this release's tool file, as scripts/upgrade.sh does.
    probe = subprocess.run(
        [python, "-I", str(Path(managed_stop.__file__)), "capability"], capture_output=True, text=True, timeout=60,
    )

    # "supported" or "unsupported" both mean the probe found the module; "legacy" means it looked under the wrong name.
    assert probe.returncode == 0 and probe.stdout.strip() != "legacy", probe.stderr


def test_a_stored_graph_failure_names_a_module_that_every_release_resolves() -> None:
    """Catches an idempotency row that a rollback to a release without `evermatter` cannot unpickle."""
    import pickle
    import pickletools

    from evermatter.writer_lease import _CanonicalCommittedFailure

    failure = _CanonicalCommittedFailure({"saved": True}, {"code": "refused"})

    stored = pickle.dumps(failure)

    named = {arg for op, arg, _ in pickletools.genops(stored) if op.name in {"SHORT_BINUNICODE", "BINUNICODE"}}
    assert "exomem.writer_lease" in named and "evermatter.writer_lease" not in named
    assert pickle.loads(stored) == failure

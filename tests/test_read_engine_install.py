"""An installed release fetches the engine of its own version from PyPI, or its status says why it has none.

The wheels are invented and PyPI's answers are too; uv is the real one, so its hash check and its folder are.
"""

from __future__ import annotations

import base64
import hashlib
import os
import platform
import shlex
import shutil
import site
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

from evermatter import __version__, read_engine_client, read_engine_install, server_runtime

ROOT = Path(__file__).resolve().parents[1]
OURS = {**read_engine_install.PUBLISHER, "claims": None}

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the read engine has Linux wheels only")


def _wheel(directory: Path, *, machine: str = platform.machine(), says: str = f"evermatter-read {__version__}") -> Path:
    """An engine wheel that also holds what no engine wheel may bring into the service: a module and a `.pth` line."""
    info = f"evermatter_core-{__version__}.dist-info"
    tag = f"py3-none-manylinux_2_17_{machine}"
    files = {
        f"evermatter_core-{__version__}.data/scripts/{read_engine_client.BINARY_NAME}": f"#!/bin/sh\necho {says}\n",
        "engine_stray.py": "",
        "engine_stray.pth": "import sys; sys.engine_stray = True\n",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: evermatter-core\nVersion: {__version__}\n",
        f"{info}/WHEEL": f"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: {tag}\n",
    }
    record = "".join(
        f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b'=').decode()},{len(text)}\n"
        for path, text in files.items()
    )
    directory.mkdir(exist_ok=True)
    wheel = directory / f"evermatter_core-{__version__}-{tag}.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, text in {**files, f"{info}/RECORD": f"{record}{info}/RECORD,,\n"}.items():
            archive.writestr(path, text)
    return wheel


@pytest.fixture
def release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The interpreter of a release's environment, which finds this checkout's package in isolated mode."""
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "release")], check=True)
    [packages] = (tmp_path / "release" / "lib").glob("python*/site-packages")
    (packages / "here.pth").write_text("\n".join([str(ROOT / "src"), *site.getsitepackages()]) + "\n", encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "release"))
    return tmp_path / "release" / "bin" / "python"


@pytest.fixture
def pypi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """PyPI's answers for the wheels of a folder. `wheels` changes an entry of the index, `proofs` a proof of origin."""
    folder = tmp_path / "wheels"
    folder.mkdir()
    uv = tmp_path / "uv"
    uv.write_text(f'#!/bin/sh\nexec {shlex.quote(shutil.which("uv"))} "$@" --no-index --find-links {folder}\n')
    uv.chmod(0o700)
    for name in [name for name in os.environ if name.startswith(("UV_", "PIP_"))]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("UV_NO_CONFIG", "1")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("EVERMATTER_UV", str(uv))

    answers = SimpleNamespace(folder=folder, entry={}, publishers=[OURS], status=200, asked=[])

    def get(url: str, **options):
        assert options["timeout"] <= 10
        answers.asked.append(url)
        request = httpx.Request("GET", url)
        if answers.status is None:
            raise httpx.ConnectError("no route", request=request)
        if "/integrity/" not in url:
            files = [
                {"filename": wheel.name, "yanked": False,
                 "hashes": {"sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}, **answers.entry}
                for wheel in sorted(folder.iterdir())
            ]
            return httpx.Response(answers.status, json={"files": files}, request=request)
        if answers.publishers is None:
            return httpx.Response(404, request=request)
        bundles = [{"publisher": publisher, "attestations": []} for publisher in answers.publishers]
        return httpx.Response(200, json={"attestation_bundles": bundles}, request=request)

    monkeypatch.setattr(httpx, "get", get)
    return answers


def _answer(python: Path, code: str) -> str:
    return subprocess.run([str(python), "-I", "-c", code], check=True, capture_output=True, text=True).stdout.strip()


def test_a_release_gets_the_engine_of_its_own_version_and_the_service_no_module_of_it(release, pypi) -> None:
    _wheel(pypi.folder)
    _wheel(pypi.folder, machine="s390x")
    before = sorted(release.parent.parent.glob("lib/python*/site-packages/*"))
    old = read_engine_client.engine_binary(release, "0.0.1")
    old.parent.mkdir(parents=True)

    assert read_engine_install.main() == 0

    engine = read_engine_client.engine_binary(release)
    assert engine.is_file() and os.access(engine, os.X_OK)
    # Found, and still off: only the switch starts it.
    assert _answer(release, "from evermatter import read_engine_client as c; print(c.availability(environ={}).reason)") == "switch"
    assert sorted(release.parent.parent.glob("lib/python*/site-packages/*")) == before
    stray = "import importlib.util as u, sys; print(u.find_spec('engine_stray'), hasattr(sys, 'engine_stray'))"
    assert _answer(release, stray) == "None False"
    # The upgrade in place takes the engine before this one away, and leaves nothing half-made.
    assert [path.name for path in release.parent.parent.glob("read-engine-*")] == [f"read-engine-{__version__}"]
    assert len(pypi.asked) == 2 and not any("s390x" in url for url in pypi.asked)

    # An engine that is in place is asked for its version and for nothing else, so a repeated install needs no network.
    pypi.status = None
    assert read_engine_install.main() == 0 and len(pypi.asked) == 2 and engine.is_file()


_SOMEONE_ELSE = {**OURS, "repository": "someone-else/evermatter"}
_WITHOUT_AN_ENGINE = [
    (None, {}, "no_wheel"),
    ({}, {"status": 404}, "no_wheel"),
    ({"machine": "s390x"}, {}, "no_wheel"),
    ({}, {"entry": {"yanked": "a fault"}}, "no_wheel"),
    ({}, {"status": None}, "index_unavailable"),
    ({}, {"status": 503}, "index_unavailable"),
    ({}, {"publishers": None}, "publisher_unproven"),
    ({}, {"publishers": []}, "publisher_unproven"),
    ({}, {"publishers": [_SOMEONE_ELSE]}, "publisher_unproven"),
    ({}, {"publishers": [{**OURS, "environment": None}]}, "publisher_unproven"),
    ({}, {"entry": {"hashes": {"sha256": "0" * 64}}}, "install_failed"),
    ({}, {"entry": {"hashes": {}}}, "install_failed"),
    ({"says": "evermatter-read 0.0.1"}, {}, "wrong_version"),
    ({"says": "&& exit 1"}, {}, "wrong_version"),
]


@pytest.mark.parametrize(("wheel", "answers", "reason"), _WITHOUT_AN_ENGINE)
def test_the_status_says_why_a_release_has_no_engine(release, pypi, wheel, answers, reason) -> None:
    """Catches an engine of unproven origin, other bytes or another version that a service could start."""
    if wheel is not None:
        _wheel(pypi.folder, **wheel)
    for name, value in answers.items():
        setattr(pypi, name, value)

    assert read_engine_install.main() == 1

    assert not read_engine_client.engine_binary(release).exists()
    assert read_engine_client.availability(environ={}, python=release).status()["summary"] == f"engine absent: {reason}"
    assert [path.name for path in release.parent.parent.glob("read-engine-*")] == [f"read-engine-{__version__}"]

    # The next run tries again.
    for path in pypi.folder.iterdir():
        path.unlink()
    _wheel(pypi.folder)
    pypi.entry, pypi.publishers, pypi.status = {}, [OURS], 200
    assert read_engine_install.main() == 0
    assert read_engine_client.availability(environ={}, python=release).reason == "switch"


@pytest.mark.parametrize("hangs", [False, True])
def test_a_password_in_the_settings_of_uv_stays_out_of_the_output(release, pypi, monkeypatch, capfd, hangs) -> None:
    """Catches uv's own message in the output of an install or in the worker's log, with the login of an index."""
    secret = "invented" + "-word"
    _wheel(pypi.folder)
    uv = pypi.folder.with_name("uv")
    uv.write_text(f"#!/bin/sh\necho 'error: https://user:{secret}@index.example/simple does not answer' >&2\n"
                  f"{'exec sleep 60' if hangs else 'exit 2'}\n")
    if hangs:
        monkeypatch.setattr(read_engine_install, "_UV_SECONDS", 1)

    assert read_engine_install.main() == 1

    said = "".join(capfd.readouterr())
    assert secret not in said and "index.example/simple does not answer" in said, "the rest of uv's message helps"
    assert "not added (install_failed)" in said


def test_a_password_in_the_setting_of_a_proxy_stays_out_of_the_output(release, monkeypatch, capfd) -> None:
    """Catches the real client's error for a proxy that it cannot read. It asks nobody then, and its message holds the
    password up to an unescaped slash."""
    first, second = "invented" + "-first", "invented" + "-second"
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("https_proxy", f"http://user:{first}/{second}@proxy.example.test:3128")

    assert read_engine_install.main() == 1

    said = "".join(capfd.readouterr())
    assert first not in said and second not in said
    assert "not added (index_unavailable)" in said


def test_an_engine_that_names_another_release_is_replaced(release, pypi) -> None:
    broken = read_engine_client.engine_binary(release)
    broken.parent.mkdir(parents=True)
    broken.write_text("#!/bin/sh\necho evermatter-read 0.0.1\n")
    broken.chmod(0o755)
    _wheel(pypi.folder)
    assert read_engine_install.main() == 0
    assert subprocess.run([str(broken)], capture_output=True, text=True).stdout == f"evermatter-read {__version__}\n"


_NOT_SAID = {"it is too slow": "exec sleep 60", "it does not start": "exit 127", "it says something else": "echo hello"}


@pytest.mark.parametrize("program", _NOT_SAID.values(), ids=_NOT_SAID)
def test_an_engine_that_did_not_say_its_version_stays_until_another_one_is_there(
    release, pypi, monkeypatch, capsys, program
) -> None:
    """Catches a good engine that a repeated install on a busy machine without a network deletes."""
    monkeypatch.setattr(read_engine_install, "_VERSION_SECONDS", 0.5)
    there = read_engine_client.engine_binary(release)
    there.parent.mkdir(parents=True)
    there.write_text(f"#!/bin/sh\n{program}\n")
    there.chmod(0o755)
    before = there.read_bytes()

    assert read_engine_install.main() == 1  # PyPI has no wheel
    pypi.status = None
    assert read_engine_install.main() == 1
    assert there.read_bytes() == before and "not added (index_unavailable); the one that is there stays" in capsys.readouterr().out
    assert read_engine_client.availability(environ={}, python=release).reason == "switch"

    pypi.status = 200
    _wheel(pypi.folder)
    monkeypatch.setattr(read_engine_install, "_VERSION_SECONDS", 10)
    there.write_text("#!/bin/sh\nkill -9 $$\n")  # says nothing either, and at once
    assert read_engine_install.main() == 0
    assert subprocess.run([str(there)], capture_output=True, text=True).stdout == f"evermatter-read {__version__}\n"


def test_an_engine_of_another_release_goes_even_when_no_other_one_can_be_had(release, pypi) -> None:
    other = read_engine_client.engine_binary(release)
    other.parent.mkdir(parents=True)
    other.write_text("#!/bin/sh\necho evermatter-read 0.0.1\n")
    other.chmod(0o755)
    pypi.status = None
    assert read_engine_install.main() == 1
    assert read_engine_client.availability(environ={}, python=release).reason == "index_unavailable"


def test_two_runs_at_once_leave_each_others_files_alone(release, pypi, monkeypatch) -> None:
    """Catches an upgrade and a run by hand of which one deletes what the other is about to put in place, and what a
    killed run left behind for good."""
    _wheel(pypi.folder)
    folder = read_engine_client.engine_binary(release).parents[1]
    left = folder.with_name(f"{folder.name}.new") / "engine" / "half"
    left.parent.mkdir(parents=True)
    left.touch()
    fetching, go_on, fetch, results = threading.Event(), threading.Event(), read_engine_install._fetch, []

    def slow(staged: Path) -> None:
        assert not left.exists()
        fetching.set()
        assert go_on.wait(60)
        fetch(staged)  # into the folder that is still there

    monkeypatch.setattr(read_engine_install, "_fetch", slow)
    first, second = (threading.Thread(target=lambda: results.append(read_engine_install.install())) for _ in range(2))
    first.start()
    assert fetching.wait(60)
    second.start()
    second.join(0.5)
    assert second.is_alive() and results == []
    go_on.set()
    for run in (first, second):
        run.join(60)
    assert results == [None, None] and len(pypi.asked) == 2, "the second one finds what the first one brought"
    assert [path.name for path in folder.parent.glob("read-engine-*")] == [folder.name]


@pytest.fixture
def worker(release, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A worker of a release without an engine, whose manager waits for one. The step puts one in place the second time."""
    engine, steps = read_engine_client.engine_binary(release), tmp_path / "steps"
    step = tmp_path / "python"
    step.write_text(
        f'#!/bin/sh\necho "$*" >> "{steps}"\nenv > "{tmp_path}/environment"\npwd > "{tmp_path}/folder"\n'
        f'[ "$(wc -l < "{steps}")" = 1 ] && exit 1\nmkdir -p "{engine.parent}"\ntouch "{engine}"\nchmod 755 "{engine}"\n')
    step.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(step))
    monkeypatch.setattr(read_engine_install, "LATER_SECONDS", (0,) * 4)
    monkeypatch.setenv(read_engine_client.SOCKET_ENV, str(tmp_path / "engine.sock"))
    return SimpleNamespace(
        steps=lambda: steps.read_text().splitlines() if steps.exists() else [], environment=tmp_path / "environment",
        folder=tmp_path / "folder")


def test_a_worker_fetches_the_engine_that_came_after_its_release(worker, monkeypatch) -> None:
    """Catches a release that stays without its engine because it was installed before PyPI had the wheel, tries without
    an end, and a step that gets the service's secrets or runs a uv that lies in the service's working directory."""
    secret = "invented" + "-token"
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", secret)
    monkeypatch.setenv("https_proxy", "http://proxy.example.test")
    read_engine_install.try_later(threading.Event())
    assert worker.steps() == ["-I -m evermatter.read_engine_install"] * 2 and not read_engine_client.awaited()
    given = worker.environment.read_text()
    assert secret not in given and "https_proxy=http://proxy.example.test" in given and "/.local/bin" in given
    assert os.path.samefile(worker.folder.read_text().strip(), sys.prefix)

    read_engine_install.try_later(threading.Event())
    assert len(worker.steps()) == 2, "an engine that is there is not fetched again"


def test_a_worker_that_ends_tries_nothing_more(worker, monkeypatch) -> None:
    monkeypatch.setattr(read_engine_install, "LATER_SECONDS", (60,))
    stop = threading.Event()
    stop.set()
    read_engine_install.try_later(stop)
    assert worker.steps() == []


@pytest.mark.parametrize(("manager_waits", "over_http"), [(True, True), (False, True), (True, False)])
def test_only_the_serving_worker_whose_manager_waits_for_an_engine_tries_again(
    worker, tmp_path, monkeypatch, manager_waits, over_http
) -> None:
    if not manager_waits:
        monkeypatch.delenv(read_engine_client.SOCKET_ENV)
    tries: list[threading.Event] = []
    monkeypatch.setattr(read_engine_install, "try_later", tries.append)
    activation = server_runtime.LocalRuntimeActivation(tmp_path)
    activation.serves_upload_sessions = over_http
    start = activation._start_component
    monkeypatch.setattr(
        activation, "_start_component", lambda label, starter: start(label, starter) if label == "read engine" else None)
    for name in ("_wait_for_recall_seed", "_wait_for_required_admission", "_downgrade_recall_runtime"):
        monkeypatch.setattr(activation, name, lambda: None)
    activation._activate()
    for thread in threading.enumerate():
        if thread.name == "read-engine-tries":
            thread.join(10)
    assert tries == [activation._shutdown] * (manager_waits and over_http)


def test_only_linux_asks_for_an_engine(release, pypi, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert read_engine_install.main() == 0
    assert pypi.asked == [] and not list(release.parent.parent.glob("read-engine-*"))


@pytest.mark.reads_repository_docs
def test_the_publisher_and_the_reasons_are_the_ones_of_the_workflow_and_the_guide() -> None:
    """Catches a renamed workflow or environment, after which every installer refuses the engine."""
    publisher = read_engine_install.PUBLISHER
    workflow = yaml.safe_load((ROOT / ".github/workflows" / publisher["workflow"]).read_text(encoding="utf-8"))
    assert workflow["jobs"]["publish-engine"]["environment"] == publisher["environment"]
    guide = (ROOT / "docs/release.md").read_text(encoding="utf-8")
    reasons = {"not_installed", *(reason for _wheel, _answers, reason in _WITHOUT_AN_ENGINE)}
    assert [reason for reason in sorted(reasons) if f"| `{reason}` |" not in guide] == []

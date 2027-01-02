"""A cell's rendered containers, run under Docker for the `store-mode-measure` mode.

The measurement compares cell processes on one GitHub-hosted runner, so it needs no cluster. Each container
comes from cellctl's own render of the cell (`render_statefulset`, `render_backup_job`, `render_restore_job`,
`render_export_job`), translated field by field: command and arguments, the environment with its Secret
references resolved from `render_secret`, the CPU and memory limits, the user, the read-only root and the
dropped capabilities, and each mount. A claim becomes a Docker volume. So a cell here runs the same
processes, with the same limits and environment, as the cell that cellctl renders.

Every measurement is read from the host: CPU and memory from the container's cgroup, and the vault's queues
from a probe container that mounts the same volumes in its own cgroup, so no reading is charged to the arm
it reads.
"""

from __future__ import annotations

import base64
import json
import secrets
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml
from cellctl.capacity import quantity
from cellctl.cell_readiness import (
    CELL_READINESS_PATH,
    REBUILD_PROGRESS,
    rebuild_evidence,
    vault_store_state,
)
from cellctl.manifests import (
    CELL_CONTAINER_NAME,
    CELL_PORT,
    INIT_CONTAINER_NAME,
    OBJECT_STORE_KEY_ID_FIELD,
    OBJECT_STORE_KEY_SECRET,
    OBJECT_STORE_KEY_SECRET_FIELD,
    CellManifestSpec,
    ResourceSettings,
    render_secret,
    render_statefulset,
)

from . import images
from .infra import docker_labels
from .shell import CommandFailed, run, wait_for

CHART_VALUES = images.REPO_ROOT / "infra/helm/platform/values.yaml"
CELL_DIRECTORY = "/data"
#: The wrapper's last line: the measured command's exit code, its largest process's peak RSS and its time.
EXIT_PREFIX = "store-measure-exit "
# Runs the rendered command as a child, reports, then waits, so the harness reads the cgroup's memory peak
# before the container (and its cgroup) goes away.
WRAPPER = (
    "import json, resource, signal, subprocess, sys, time\n"
    "started = time.monotonic()\n"
    "code = subprocess.call(sys.argv[1:])\n"
    "usage = resource.getrusage(resource.RUSAGE_CHILDREN)\n"
    "print(" + repr(EXIT_PREFIX) + " + json.dumps({'exit': code, 'maxrss_kib': usage.ru_maxrss,"
    " 'seconds': time.monotonic() - started}), flush=True)\n"
    "signal.pause()\n"
)
SYNTH_VAULT = images.REPO_ROOT / "scripts/synth_vault.py"
# A fresh vault's first-start recall rebuild exceeds the phase budgets, so every arm disables that rebuild.
ARM_ENV = {"EVERMATTER_RECALL_REEMBED": "off"}
# The recall switch does not reach a store-mode vault's vector drain. After cell-init's migration that drain
# stamps every page again (vault_store/vectors.py), and the seed holds no vectors because recall is off, so a store
# arm encodes the whole vault, for longer than any phase, while no file arm does. Embeddings off in every arm of a
# paired job removes that work from all arms alike; the store-load drill that sets the read bars runs this way too.
PAIRED_ARM_ENV = {**ARM_ENV, "EVERMATTER_DISABLE_EMBEDDINGS": "1"}


def chart_resources() -> ResourceSettings:
    """The serving size every cell renders with: the platform chart's `cellctl.cellResources`."""

    values = yaml.safe_load(CHART_VALUES.read_text(encoding="utf-8"))["cellctl"]["cellResources"]
    return ResourceSettings(cpu_request=values["cpuRequest"], cpu_limit=str(values["cpuLimit"]),
                            memory_request=values["memoryRequest"], memory_limit=values["memoryLimit"],
                            passage_matrix_budget=values["passageMatrixBudget"])


def memory_bytes(value: str) -> int:
    return int(quantity(value))


def secret_values(secret: Mapping[str, Any]) -> dict[str, str]:
    return {key: base64.b64decode(value).decode("utf-8") for key, value in secret.get("data", {}).items()}


@dataclass(frozen=True)
class Volumes:
    """Where each of a pod's volumes lives: a claim by its claim name, and the emptyDirs kept on a named volume
    so that a probe can read them (the app log lives in `/tmp`). Any other emptyDir becomes a tmpfs."""

    claims: Mapping[str, str]
    shared: Mapping[str, str] = field(default_factory=dict)


def translate(pod: Mapping[str, Any], container: Mapping[str, Any], *, secrets_by_name: Mapping[str, Mapping[str, str]],
              volumes: Volumes, env_override: Mapping[str, str] = {}, field_values: Mapping[str, str] = {},
              limits: bool = True) -> tuple[list[str], dict[str, str], list[str]]:
    """`docker run` flags, the environment, and the argv of one rendered container.

    A Secret reference that the render marks optional and that no Secret holds is left out, as the kubelet
    does; any other missing value fails by name.
    """

    env: dict[str, str] = {}
    for entry in container.get("env", []):
        name = entry["name"]
        if "value" in entry:
            env[name] = entry["value"]
            continue
        source = entry.get("valueFrom", {})
        if "secretKeyRef" in source:
            ref = source["secretKeyRef"]
            value = secrets_by_name.get(ref["name"], {}).get(ref["key"])
            if value is None and not ref.get("optional"):
                raise KeyError(f"{name} reads {ref['name']}/{ref['key']}, which the run did not render")
            if value is not None:
                env[name] = value
        elif "fieldRef" in source:
            env[name] = field_values[source["fieldRef"]["fieldPath"]]
        else:
            raise KeyError(f"{name} has a value source this translation does not implement")
    env.update(env_override)

    flags: list[str] = []
    if limits:
        bound = container.get("resources", {}).get("limits", {})
        if "cpu" in bound:
            flags += ["--cpus", str(quantity(bound["cpu"]))]
        if "memory" in bound:
            flags += ["--memory", str(memory_bytes(bound["memory"])), "--memory-swap", str(memory_bytes(bound["memory"]))]
    context = {**pod.get("securityContext", {}), **container.get("securityContext", {})}
    if "runAsUser" in context:
        flags += ["--user", f"{context['runAsUser']}:{context.get('runAsGroup', context['runAsUser'])}"]
    if context.get("readOnlyRootFilesystem"):
        flags.append("--read-only")
    for capability in context.get("capabilities", {}).get("drop", []):
        flags += ["--cap-drop", capability]
    if context.get("allowPrivilegeEscalation") is False:
        flags += ["--security-opt", "no-new-privileges"]

    declared = {volume["name"]: volume for volume in pod.get("volumes", [])}
    for mount in container.get("volumeMounts", []):
        volume = declared[mount["name"]]
        suffix = ":ro" if mount.get("readOnly") else ""
        if "persistentVolumeClaim" in volume:
            claim = volume["persistentVolumeClaim"]
            read_only = mount.get("readOnly") or claim.get("readOnly")
            flags += ["-v", f"{volumes.claims[claim['claimName']]}:{mount['mountPath']}{':ro' if read_only else ''}"]
        elif mount["name"] in volumes.shared:
            flags += ["-v", f"{volumes.shared[mount['name']]}:{mount['mountPath']}{suffix}"]
        elif "emptyDir" in volume:
            flags += ["--tmpfs", f"{mount['mountPath']}:rw,exec,mode=1777"]
        else:
            raise KeyError(f"volume {mount['name']} has a source this translation does not implement")
    argv = [*container.get("command", []), *container.get("args", [])]
    return flags, env, argv


@dataclass
class Docker:
    """The run's Docker resources: every container and volume it creates, labelled, and removed at the end."""

    run_id: str
    workdir: Path
    containers: list[str] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)
    networks: list[str] = field(default_factory=list)

    def name(self, suffix: str) -> str:
        return f"store-measure-{self.run_id}-{suffix}"

    def volume(self, suffix: str) -> str:
        name = self.name(suffix)
        run(["docker", "volume", "create", *docker_labels(self.run_id), name])
        self.volumes.append(name)
        return name

    def network(self, suffix: str) -> str:
        name = self.name(suffix)
        run(["docker", "network", "create", *docker_labels(self.run_id), name])
        self.networks.append(name)
        return name

    def remove_network(self, name: str) -> None:
        run(["docker", "network", "rm", name], check=False, timeout=600)
        if name in self.networks:
            self.networks.remove(name)

    def remove_volume(self, name: str) -> None:
        run(["docker", "volume", "rm", "-f", name], check=False, timeout=600)
        if name in self.volumes:
            self.volumes.remove(name)

    def env_file(self, name: str, env: Mapping[str, str]) -> Path:
        """The environment on a private file, so that no token or password reaches a process list."""

        path = self.workdir / f"{name}.env"
        path.touch(mode=0o600)
        path.write_text("".join(f"{key}={value}\n" for key, value in env.items()), encoding="utf-8")
        return path

    def termination_log(self, name: str) -> Path:
        """The container's termination message file, which the kubelet gives every container."""

        return self.workdir / f"{name}.termination"

    def start(self, name: str, image: str, flags: Sequence[str], env: Mapping[str, str], argv: Sequence[str], *,
              detach: bool = True, interactive: bool = False) -> None:
        self.remove(name)
        self.containers.append(name)
        termination = self.termination_log(name)
        termination.write_text("", encoding="ascii")
        termination.chmod(0o666)  # written by the cell's user; the run's workdir is private
        command = ["docker", "run", *(["-d"] if detach else []), *(["-i"] if interactive else []), "--name", name,
                   *docker_labels(self.run_id), "--env-file", str(self.env_file(name, env)), *flags,
                   "-v", f"{termination}:/dev/termination-log", "--entrypoint", argv[0], image, *argv[1:]]
        run(command, timeout=300)

    def remove(self, name: str) -> None:
        # A loaded Docker daemon can take minutes to answer; a removal is never the measured part.
        run(["docker", "rm", "-f", name], check=False, timeout=600)
        if name in self.containers:
            self.containers.remove(name)

    def helper(self, image: str, mounts: Sequence[str], argv: Sequence[str], *, user: str = "0",
               timeout: float = 1800) -> str:
        """A one-shot root helper on the arm's image: volume setup, copies and listings. It never runs a cell."""

        result = run(["docker", "run", "--rm", *docker_labels(self.run_id), "--user", user, "--network", "none",
                      *[flag for mount in mounts for flag in ("-v", mount)], "--entrypoint", argv[0], image,
                      *argv[1:]], timeout=timeout)
        return result.stdout

    def cleanup(self) -> None:
        """Remove every container, then every volume and network; one that fails does not keep the others."""

        failed: list[str] = []
        for remove, names in ((self.remove, list(self.containers)), (self.remove_volume, list(self.volumes)),
                              (self.remove_network, list(self.networks))):
            for name in names:
                try:
                    remove(name)
                except (subprocess.SubprocessError, OSError):
                    failed.append(name)
        if failed:
            raise RuntimeError(f"{len(failed)} Docker resources of run {self.run_id} were not removed")


def cgroup_directory(container: str) -> Path:
    """The container's cgroup v2 directory on the host, from its first process's own record."""

    pid = run(["docker", "inspect", "-f", "{{.State.Pid}}", container]).stdout.strip()
    if pid == "0":
        code = run(["docker", "inspect", "-f", "{{.State.ExitCode}}", container]).stdout.strip()
        raise RuntimeError(f"container {container} exited {code} before its cgroup was read")
    line = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").splitlines()[0]
    return Path("/sys/fs/cgroup") / line.split("::", 1)[1].lstrip("/")


def cpu_usage_usec(directory: Path) -> int:
    for line in (directory / "cpu.stat").read_text(encoding="utf-8").splitlines():
        key, value = line.split()
        if key == "usage_usec":
            return int(value)
    raise KeyError("cpu.stat has no usage_usec")


def memory_peak_bytes(directory: Path) -> int | None:
    try:
        return int((directory / "memory.peak").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def run_wrapped(docker: Docker, name: str, image: str, flags: Sequence[str], env: Mapping[str, str],
                argv: Sequence[str], *, timeout: float) -> dict[str, Any]:
    """Run one rendered container to its end under the wrapper; its exit, peak RSS, cgroup peak and time."""

    started = time.monotonic()
    docker.start(name, image, flags, env, ["python3", "-c", WRAPPER, *argv])
    directory = cgroup_directory(name)

    def finished() -> dict[str, Any] | None:
        logs = run(["docker", "logs", "--tail", "20", name], check=False).stdout
        for line in reversed(logs.splitlines()):
            if line.startswith(EXIT_PREFIX):
                return json.loads(line[len(EXIT_PREFIX):])
        state = run(["docker", "inspect", "-f", "{{.State.Running}}", name], check=False).stdout.strip()
        if state != "true":
            raise RuntimeError(f"container {name} stopped before its command reported")
        return None

    try:
        outcome = wait_for(finished, timeout=timeout, interval=1.0, description=f"{name} to finish",
                           retry_exceptions=())
        peak = memory_peak_bytes(directory)
        output = run(["docker", "logs", name], check=False).stdout
    finally:
        docker.remove(name)
    return {"exit": outcome["exit"], "peak_rss_bytes": outcome["maxrss_kib"] * 1024, "cgroup_peak_bytes": peak,
            "seconds": outcome["seconds"], "wall_seconds": time.monotonic() - started,
            "termination": docker.termination_log(name).read_text(encoding="utf-8", errors="replace")[:2000],
            "output": output[: output.rfind(EXIT_PREFIX)] if EXIT_PREFIX in output else output}


# Runs in a probe container beside an arm, on the arm's volumes and environment, in its own cgroup.
PROBE = r'''
import json, os, sys
from pathlib import Path
try:
    import evermatter as package
except ImportError:  # an image from before the rename
    import exomem as package
name = package.__name__
index_sync = __import__(name + ".index_sync", fromlist=["x"])
store_mode = __import__(name + ".vault_store.mode", fromlist=["x"])
vault = Path("/data/vault")

def state():
    status = store_mode.status(vault)
    keep = ("mode", "queued_projections", "derived", "derived_pending", "derived_failed", "pages")
    out = {"vault_store": {key: status.get(key) for key in keep}}
    if status.get("mode") != "store":
        out["deferred"] = index_sync.deferred_work_status(vault)
    return out

def holds():
    # Every governed mutation's journal record, from the product's own journal path and its one rotated file.
    journal = __import__(name + ".mutation_journal", fromlist=["x"]).journal_path()
    found = []
    for path in (journal.with_name(journal.name + ".1"), journal):
        try:
            handle = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    found.append([record.get("ts_utc"), record.get("boundary_hold_ms")])
    return {"holds": found}

def fence():
    try:
        embedded_lease = __import__(name + ".embedded_lease", fromlist=["x"])
    except ImportError:  # an image up to 0.267.0
        embedded_lease = __import__(name + ".cell_lease", fromlist=["x"])
    cloud_cell = __import__(name + ".cloud_cell", fromlist=["x"])
    authority = __import__(name + ".collection_store.authority", fromlist=["x"])
    coordinator = __import__(name + ".lease_coordinator", fromlist=["x"])
    marker = authority.read_marker(vault)
    marker = json.loads(marker) if isinstance(marker, (str, bytes)) else marker
    store = coordinator.SQLiteLeaseStore(embedded_lease.database_path(vault))
    held = store.collection_store_fence(cloud_cell.configured_cell_id())
    return {"fence_generation": held.get("generation"),
            "marker_generation": (marker or {}).get("collection_store_fence", {}).get("generation")}

def page(path):
    # Whether the store itself holds the page, whatever the service answers about it.
    connection = __import__(name + ".collection_store.connection", fromlist=["x"])
    conn = __import__("sqlite3").connect("file:" + str(connection.store_path(vault)) + "?mode=ro", uri=True)
    try:
        return {"rows": conn.execute("SELECT count(*) FROM store_pages WHERE path = ?", (path,)).fetchone()[0]}
    finally:
        conn.close()

def drop(stem):
    kb = vault / "Knowledge Base" / "Notes"
    kb.mkdir(parents=True, exist_ok=True)
    (kb / (stem + ".md")).write_text("# " + stem + "\n\nA page written beside the service, for its sweep.\n")
    return {"ok": True}

for line in sys.stdin:
    request = json.loads(line)
    try:
        op = request["op"]
        reply = (state() if op == "state" else holds() if op == "holds"
                 else fence() if op == "fence" else page(request["path"]) if op == "page" else drop(request["stem"]))
    except Exception as error:
        reply = {"error": type(error).__name__}
    print(json.dumps(reply, default=str), flush=True)
'''

# Lists every file under the backup roots of a clone: path, size and modification time.
LISTING = r'''
import json, os, sys
out = {}
for root in ("/data/vault", "/data/host"):
    for directory, _, names in os.walk(root):
        for name in names:
            path = os.path.join(directory, name)
            try:
                stat = os.lstat(path)
            except OSError:
                continue
            out[path] = [stat.st_size, stat.st_mtime_ns]
print(json.dumps(out, separators=(",", ":")))
'''

# Writes the synthetic vault with the shared generator, as the cell's own user.
# The generator's source arrives as an argument, not a mount, so no host file mode can hide it from the cell's user.
SEED = r'''
import json, sys, types
from pathlib import Path
synth_vault = types.ModuleType("synth_vault")
exec(compile(sys.argv[1], "synth_vault.py", "exec"), synth_vault.__dict__)
gen_dense_vault = synth_vault.gen_dense_vault
pages, links, sources = int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
rels = gen_dense_vault(Path("/data/vault"), pages, links_per_note=links, sources=sources, relations=True, ids=True)
print(json.dumps({"pages": len(rels) + sources}))
'''


class Probe:
    """One long-lived probe container per arm; one JSON line per request."""

    def __init__(self, docker: Docker, name: str, image: str, flags: Sequence[str], env: Mapping[str, str]) -> None:
        self.docker, self.name = docker, name
        docker.remove(name)
        docker.containers.append(name)
        self.process = subprocess.Popen(
            ["docker", "run", "--rm", "-i", "--name", name, *docker_labels(docker.run_id),
             "--env-file", str(docker.env_file(name, env)), *flags, "--cpus", "1",
             "--entrypoint", "python3", image, "-u", "-c", PROBE],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

    def ask(self, request: Mapping[str, Any]) -> dict[str, Any]:
        assert self.process.stdin is not None and self.process.stdout is not None
        self.process.stdin.write(json.dumps(request) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError(f"probe {self.name} ended")
        return json.loads(line)

    def close(self) -> None:
        if self.process.stdin is not None:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.docker.remove(self.name)


def counts_are_zero(value: Any) -> bool:
    """Every `count` in a deferred-work report is zero; an unknown count is not."""

    if isinstance(value, dict):
        return all(counts_are_zero(item) if key != "count" else item == 0 for key, item in value.items())
    if isinstance(value, list):
        return all(counts_are_zero(item) for item in value)
    return True


def queues_empty(state: Mapping[str, Any]) -> bool:
    """No queued projection or derivation in store mode, no deferred index work in file mode."""

    store = state.get("vault_store") or {}
    if store.get("mode") == "store":
        return store.get("queued_projections") == 0 and store.get("derived_pending") == 0
    return store.get("mode") == "file" and counts_are_zero(state.get("deferred"))


@dataclass
class Arm:
    """One cell: its volumes, its rendered containers and, once started, its serving container and probe."""

    docker: Docker
    label: str
    image: str
    cpu_limit: str | None = None
    cell_id: str = field(default_factory=lambda: "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz234567")
                                                         for _ in range(16)))
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    backup_password: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    data: str = ""
    tmp: str = ""
    port: int | None = None
    cgroup: Path | None = None
    probe: Probe | None = None
    env: Mapping[str, str] = field(default_factory=lambda: dict(ARM_ENV))

    def __post_init__(self) -> None:
        if not self.data:
            self.data = self.docker.volume(f"{self.label}-data")
            self.tmp = self.docker.volume(f"{self.label}-tmp")
            self.own(self.data)
            self.own(self.tmp)

    @property
    def serving(self) -> str:
        return self.docker.name(f"{self.label}-cell")

    def spec(self, *, key: tuple[str, str] | None = None) -> CellManifestSpec:
        resources = chart_resources()
        if self.cpu_limit is not None:
            resources = replace(resources, cpu_limit=self.cpu_limit)
        return CellManifestSpec(
            cell_id=self.cell_id, image=self.image, replicas=1, read_only=False, resources=resources,
            bearer_current=self.token, backup_password=self.backup_password, local_volume=True,
            store_migration=key[0] if key else None, store_restore_point=key[1] if key else None,
        )

    def secrets(self, spec: CellManifestSpec) -> dict[str, dict[str, str]]:
        # The object store key is the custodian's Secret; restic here writes to a local repository.
        return {spec.secret_name: secret_values(render_secret(spec)),
                OBJECT_STORE_KEY_SECRET: {OBJECT_STORE_KEY_ID_FIELD: "rehearsal", OBJECT_STORE_KEY_SECRET_FIELD: "rehearsal"}}

    def own(self, volume: str) -> None:
        self.docker.helper(self.image, [f"{volume}:/target"], ["chown", "10001:10001", "/target"])

    def pod(self, spec: CellManifestSpec) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        statefulset = render_statefulset(spec)
        pod = statefulset["spec"]["template"]["spec"]
        init = next(c for c in pod["initContainers"] if c["name"] == INIT_CONTAINER_NAME)
        serving = next(c for c in pod["containers"] if c["name"] == CELL_CONTAINER_NAME)
        return pod, init, serving

    def _translate(self, spec: CellManifestSpec, pod: Mapping[str, Any], container: Mapping[str, Any],
                   **kwargs: Any) -> tuple[list[str], dict[str, str], list[str]]:
        return translate(pod, container, secrets_by_name=self.secrets(spec),
                         volumes=Volumes(claims={spec.pvc_name: self.data}, shared={"tmp": self.tmp}),
                         env_override=self.env, field_values={"metadata.uid": str(uuid.uuid4())}, **kwargs)

    def start(self, *, key: tuple[str, str] | None = None, ready_timeout: float) -> dict[str, Any]:
        """cell-init under the wrapper, then the serving container until its readiness answers 200."""

        spec = self.spec(key=key)
        pod, _, serving = self.pod(spec)
        started = time.monotonic()
        outcome = self.init(key=key, timeout=ready_timeout)
        flags, env, argv = self._translate(spec, pod, serving)
        self.docker.start(self.serving, self.image, [*flags, "-p", f"127.0.0.1::{CELL_PORT}"], env, argv)
        published = run(["docker", "port", self.serving, f"{CELL_PORT}/tcp"]).stdout.strip().splitlines()[0]
        self.port = int(published.rsplit(":", 1)[1])
        self.cgroup = cgroup_directory(self.serving)
        # cellctl's own reader decides whether a not-ready answer shows catalogue progress (D10), which G1
        # counts against the rebuild cap instead of the ready deadline.
        progress_seconds, last, body = 0.0, time.monotonic(), b""
        while True:
            status, body = self.readiness_raw()
            now = time.monotonic()
            if status == 200:
                break
            if rebuild_evidence(body) == REBUILD_PROGRESS:
                progress_seconds += now - last
            last = now
            if now - started > ready_timeout:
                raise TimeoutError(f"{self.label} was not ready within its budget")
            time.sleep(2.0)
        mode, last_outcome = vault_store_state(body)
        probe_flags, probe_env, _ = self._translate(spec, pod, serving, limits=False)
        self.probe = Probe(self.docker, self.docker.name(f"{self.label}-probe"), self.image, probe_flags, probe_env)
        return {"init": {key: outcome[key] for key in ("exit", "peak_rss_bytes", "cgroup_peak_bytes", "seconds")},
                "init_output": outcome["output"], "seconds_to_ready": time.monotonic() - started,
                "seconds_with_catalogue_progress": progress_seconds, "mode": mode, "last_outcome": last_outcome}

    def init(self, *, key: tuple[str, str] | None = None, timeout: float) -> dict[str, Any]:
        """cell-init alone, under the wrapper; a refusal fails with cell-init's own content-free code."""

        spec = self.spec(key=key)
        pod, init, _ = self.pod(spec)
        flags, env, argv = self._translate(spec, pod, init)
        outcome = run_wrapped(self.docker, self.docker.name(f"{self.label}-init"), self.image, flags, env, argv,
                              timeout=timeout)
        if outcome["exit"] != 0:
            raise RuntimeError(f"cell-init of {self.label} exited {outcome['exit']}: {init_code(outcome['output'])}")
        return outcome

    def readiness_raw(self) -> tuple[int | None, bytes]:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{CELL_READINESS_PATH}", timeout=5) as reply:
                return reply.status, reply.read()
        except urllib.error.HTTPError as refused:
            return refused.code, refused.read()
        except (urllib.error.URLError, OSError):
            return None, b""

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def cpu_usec(self) -> int:
        assert self.cgroup is not None
        return cpu_usage_usec(self.cgroup)

    def stop(self) -> None:
        """Stop as the kubelet does: SIGTERM, then the pod's rendered grace period. A killed cell would leave
        its writer lease held, and the next start would wait out the lease's TTL."""

        if self.probe is not None:
            self.probe.close()
            self.probe = None
        grace = self.pod(self.spec())[0]["terminationGracePeriodSeconds"]
        run(["docker", "stop", "--time", str(grace), self.serving], check=False, timeout=grace + 300)
        self.docker.remove(self.serving)
        self.port, self.cgroup = None, None

    def seed(self, pages: int, *, links: int, sources: int) -> dict[str, Any]:
        """Write the synthetic vault into a vault that cell-init has created and the cell is not serving."""

        output = self.docker.helper(self.image, [f"{self.data}:/data"],
                                    ["python3", "-c", SEED, SYNTH_VAULT.read_text(encoding="utf-8"), str(pages),
                                     str(links), str(sources)], user="10001:10001")
        return json.loads(output.strip().splitlines()[-1])

    def listing(self, volume: str | None = None) -> dict[str, list[int]]:
        output = self.docker.helper(self.image, [f"{volume or self.data}:/data:ro"], ["python3", "-c", LISTING])
        return json.loads(output)

    def copy_to(self, target: str) -> None:
        self.docker.helper(self.image, [f"{self.data}:/source:ro", f"{target}:/target"],
                           ["sh", "-c", "cp -a /source/. /target/"])

    def clone(self, target: str) -> None:
        """A hot clone: the serving cell frozen, its volume copied, then thawed. Like a snapshot of a live
        volume, the copy holds what the cell had written, commits still only in a WAL included."""

        run(["docker", "pause", self.serving])
        try:
            self.copy_to(target)
        finally:
            run(["docker", "unpause", self.serving])


def init_code(output: str) -> str | None:
    """cell-init's `--json` answer's error code, the only part of its output a failure names."""

    for line in reversed(output.splitlines()):
        try:
            answer = json.loads(line)
        except ValueError:
            continue
        if isinstance(answer, dict):
            return answer.get("error_code")
    return None


def du_bytes(docker: Docker, image: str, volume: str) -> int:
    output = docker.helper(image, [f"{volume}:/target:ro"], ["du", "-sb", "/target"])
    return int(output.split()[0])


def cpu_fraction(start: Mapping[str, int], end: Mapping[str, int], seconds: float) -> dict[str, float]:
    """Mean millicores of each arm over a window."""

    return {arm: (end[arm] - start[arm]) / 1000 / seconds for arm in start}


def run_failed(error: BaseException) -> str:
    """A content-free name for a failed command: the type and, for a command, its exit code."""

    if isinstance(error, CommandFailed):
        return f"CommandFailed({error.returncode})"
    return type(error).__name__


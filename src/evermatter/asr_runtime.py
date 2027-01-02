"""Allocation-light policy for the CTranslate2 ASR runtime.

This deliberately does not depend on torch: faster-whisper owns a separate
CTranslate2 CUDA stack, so torch readiness says nothing about ASR readiness.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from . import cuda_containment, resource_status
from . import mode as mode_module

ASR_DEVICE_ENV = "EVERMATTER_ASR_DEVICE"
ASR_COMPUTE_TYPE_ENV = "EVERMATTER_ASR_COMPUTE_TYPE"
CPU_DEFAULT_COMPUTE_TYPE = "int8"
CUDA_DEFAULT_COMPUTE_TYPE = "float16"
_INT8_TYPES = frozenset({"int8", "int8_float16", "int8_float32", "int8_bfloat16"})
COMPUTE_RUNTIME_MARKERS = (
    "cublas",
    "cudnn",
    "cuda driver",
    "cuda error",
    "cudart",
    "failed to initialize cuda",
    "failed to load cuda",
    "no cuda-capable device",
)
_COMPUTE_RUNTIME_ERROR_RE = re.compile(
    r"^(?:ASR(?:ComputeRuntimeError|RuntimeRefusal)|RuntimeError|OSError):.*"
    r"(?:\bcublas(?:\s|_| failed)|\bcudnn(?:\s|_| failed)|"
    r"\bcuda (?:driver (?:version|is insufficient)|error)|\bcudart(?:\s|_| failed)|"
    r"failed to (?:initialize|load) cuda|no cuda-capable device)",
    re.IGNORECASE,
)


class ASRComputeRuntimeError(RuntimeError):
    """CTranslate2 failed to initialize or execute its CUDA runtime."""


class ASRRuntimeRefusal(ASRComputeRuntimeError):
    """An explicitly requested or unsafe ASR runtime cannot be selected."""


class ASRGpuBusy(RuntimeError):
    """An explicitly requested GPU is healthy but another process holds its memory right now.

    That is a passing state and not a broken runtime. It deliberately is not an
    `ASRComputeRuntimeError`: that type blocks the job until the operator repairs
    something, while the caller of this one keeps the job pending and tries again later.
    """


class ASRJobNeedsRoom(ASRGpuBusy):
    """One recording waits for more GPU memory than it ran out of; the GPU can still take the other recordings."""


class ASRExceedsGpu(RuntimeError):
    """A recording ran out of GPU memory although the card had about all of it free, so no wait can help."""


EXCEEDS_GPU_ACTION = "set EVERMATTER_ASR_DEVICE to auto, so that the recording can run on the CPU, then retry it"


class ASROutOfMemory(RuntimeError):
    """A speech stage ran out of GPU memory after its model loaded, so this process's device context is suspect.

    It is neither an `ASRComputeRuntimeError`, which blocks the job, nor an `ASRGpuBusy`: the media child
    pins the job (`after_out_of_memory`) and ends, and a fresh child runs it. `free_mib` is what the probe
    read before the model that failed was loaded; None where no probe read it.
    """

    def __init__(self, message: str, *, free_mib: int | None) -> None:
        super().__init__(message)
        self.free_mib = free_mib


@dataclass(frozen=True)
class ASRProbe:
    cuda_available: bool
    cuda_types: frozenset[str]
    cpu_types: frozenset[str]
    compute_capability: tuple[int, int] | None
    reason: str | None = None
    #: The device works but another process holds its memory now; `cuda_available` is False meanwhile.
    busy: bool = False
    #: The free GPU memory, in MiB, that nvidia-smi read; None where the probe did not get that far.
    free_mib: int | None = None
    #: The memory of the whole GPU, in MiB; None where the probe did not read it.
    total_mib: int | None = None


@dataclass(frozen=True)
class ASRSelection:
    device: str
    compute_type: str
    probe: ASRProbe


def _requested_device() -> tuple[str, bool]:
    if mode_module.service_profile_enabled():
        return "cpu", True
    raw = os.environ.get(ASR_DEVICE_ENV, "").strip().lower()
    if raw in {"cpu", "cuda"}:
        return raw, True
    # Historical auto/gpu means automatic; unknown values are invalid instead of
    # silently turning a typo into a different accelerator choice.
    if raw in {"", "auto", "gpu"}:
        return "auto", False
    raise ASRRuntimeRefusal(f"unsupported {ASR_DEVICE_ENV}={raw!r}; choose cpu or cuda")


def _requested_compute_type() -> str | None:
    raw = os.environ.get(ASR_COMPUTE_TYPE_ENV, "").strip().lower()
    if not raw:
        return None
    if raw == "auto":
        raise ASRRuntimeRefusal(
            f"{ASR_COMPUTE_TYPE_ENV}=auto is unsafe; choose a concrete CTranslate2 type"
        )
    return raw


def _cuda_type_allowed(value: str, probe: ASRProbe) -> bool:
    capability = probe.compute_capability
    if capability is not None and capability[0] >= 12 and value in _INT8_TYPES:
        return False
    return value in probe.cuda_types


def _refuse_type(value: str, device: str, probe: ASRProbe) -> ASRRuntimeRefusal:
    capability = probe.compute_capability
    if device == "cuda" and capability is not None and capability[0] >= 12 and value in _INT8_TYPES:
        return ASRRuntimeRefusal(
            f"{value} is unsafe on sm_{capability[0]}{capability[1]} despite CTranslate2 capability reporting; use float16"
        )
    supported = sorted(probe.cuda_types if device == "cuda" else probe.cpu_types)
    return ASRRuntimeRefusal(
        f"{value!r} is not supported for ASR on {device}; choose one of {', '.join(supported) or 'none'}"
    )


def select_asr_runtime(*, probe: ASRProbe | None = None) -> ASRSelection:
    """Resolve a concrete faster-whisper device/type without consulting torch."""
    probe = probe or probe_asr_runtime()
    requested_device, _ = _requested_device()
    override = _requested_compute_type()
    mode = mode_module.resolve_mode()

    if requested_device == "cpu" or (requested_device == "auto" and mode == "quiet"):
        selected = override or CPU_DEFAULT_COMPUTE_TYPE
        if selected not in probe.cpu_types:
            raise _refuse_type(selected, "cpu", probe)
        return ASRSelection("cpu", selected, probe)

    cuda_admitted = probe.cuda_available and CUDA_DEFAULT_COMPUTE_TYPE in probe.cuda_types
    if requested_device == "cuda":
        if not probe.cuda_available:
            if probe.busy:
                raise ASRGpuBusy(probe.reason or "the GPU is busy")
            raise ASRRuntimeRefusal(probe.reason or "CUDA ASR is not admitted")
        selected = override or CUDA_DEFAULT_COMPUTE_TYPE
        if not _cuda_type_allowed(selected, probe):
            raise _refuse_type(selected, "cuda", probe)
        return ASRSelection("cuda", selected, probe)

    # Normal/performance automatic routing may use CUDA only after ASR-specific
    # admission. A requested concrete type can fall back only if it is exactly
    # CPU-supported; never silently replace an operator choice.
    if cuda_admitted and (override is None or _cuda_type_allowed(override, probe)):
        return ASRSelection("cuda", override or CUDA_DEFAULT_COMPUTE_TYPE, probe)
    if override is not None:
        if override not in probe.cpu_types:
            raise _refuse_type(override, "cpu", probe)
        return ASRSelection("cpu", override, probe)
    if CPU_DEFAULT_COMPUTE_TYPE not in probe.cpu_types:
        raise _refuse_type(CPU_DEFAULT_COMPUTE_TYPE, "cpu", probe)
    return ASRSelection("cpu", CPU_DEFAULT_COMPUTE_TYPE, probe)


def probe_asr_runtime() -> ASRProbe:
    """Allocation-free CTranslate2 capability/headroom admission probe.

    This function is called only from the disposable media worker. Status and
    doctor report cached policy and must not invoke it.
    """
    try:
        import ctranslate2

        cpu_types = frozenset(ctranslate2.get_supported_compute_types("cpu"))
        count = int(ctranslate2.get_cuda_device_count())
        if count < 1:
            # A failed preflight hid the devices, so the supervisor's reason says more than "none".
            reason = cuda_containment.preflight_failure() or "no CTranslate2 CUDA device"
            return ASRProbe(False, frozenset(), cpu_types, None, reason)
        cuda_types = frozenset(ctranslate2.get_supported_compute_types("cuda", 0))
    except Exception as exc:  # noqa: BLE001 - broken CT2 is a soft CPU posture unless explicit CUDA
        return ASRProbe(False, frozenset(), frozenset({CPU_DEFAULT_COMPUTE_TYPE}), None, str(exc))
    try:
        capability, free_mib, total_mib = _nvidia_headroom()
    except Exception as exc:  # noqa: BLE001 - nvidia-smi is an optional admission source
        return ASRProbe(False, cuda_types, cpu_types, None, f"NVIDIA headroom probe failed: {exc}")
    needed_mib = resource_status.min_free_vram_mb()
    if total_mib < needed_mib:
        # No amount of waiting frees memory the card does not have, so this stays a visible refusal.
        reason = f"the GPU has {total_mib} MiB of memory in total and ASR needs {needed_mib} MiB free"
        return ASRProbe(False, cuda_types, cpu_types, capability, reason, free_mib=free_mib)
    if free_mib < needed_mib:
        reason = f"insufficient free GPU memory for ASR: {free_mib} MiB free, {needed_mib} MiB needed"
        return ASRProbe(False, cuda_types, cpu_types, capability, reason, busy=True, free_mib=free_mib, total_mib=total_mib)
    return ASRProbe(True, cuda_types, cpu_types, capability, free_mib=free_mib, total_mib=total_mib)


def _nvidia_headroom() -> tuple[tuple[int, int], int, int]:
    """Read compute capability, free MiB and total MiB through nvidia-smi; it never creates a CUDA context.

    Raises when nvidia-smi is absent or cannot answer, which is a broken probe and not a busy GPU.
    """
    exe = resource_status.find_nvidia_smi()
    if exe is None:
        raise FileNotFoundError("nvidia-smi not found")
    result = subprocess.run(
        [exe, "--query-gpu=compute_cap,memory.free,memory.total", "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        check=True,
    )
    row = result.stdout.splitlines()[0].split(",")
    major, minor = (int(part) for part in row[0].strip().split(".", 1))
    return (major, minor), int(row[1].strip()), int(row[2].strip())


def is_compute_runtime_failure(error: BaseException | str) -> bool:
    """Conservatively identify native CUDA runtime failures, never bad media."""
    message = (
        f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
    )
    return _COMPUTE_RUNTIME_ERROR_RE.search(message) is not None


def is_cuda_out_of_memory(error: BaseException) -> bool:
    """A failed CUDA allocation inside CTranslate2.

    CTranslate2 raises a plain RuntimeError for it and has no type of its own, so its documented
    message ("CUDA failed with error out of memory"; cuBLAS "CUBLAS_STATUS_ALLOC_FAILED") is the signal.
    """
    message = str(error)
    return isinstance(error, RuntimeError) and (
        "out of memory" in message.lower() or "CUBLAS_STATUS_ALLOC_FAILED" in message
    )


def as_gpu_busy(error: BaseException) -> ASRGpuBusy | None:
    """A failed CUDA allocation on an explicit CUDA device means another process took the memory since the probe.

    The free-memory probe is a cheap pre-check: it cannot know what loading the model needs, and the
    card can fill between the probe and the load. Automatic mode is not covered: it already
    chose CUDA only for a card that admitted ASR, and an explicit device is the one that must wait.
    """
    if not is_cuda_out_of_memory(error) or _requested_device()[0] != "cuda":
        return None
    return ASRGpuBusy(f"the GPU ran out of memory while loading the speech model: {error}")


def cpu_selection_after_cuda_oom(selection: ASRSelection, error: BaseException) -> ASRSelection | None:
    """The CPU selection for a job whose automatic CUDA choice ran out of memory while loading, else None.

    Automatic mode chose CUDA from the free memory at the probe, and another process took it since.
    The job can run on the CPU, so it does not wait. An explicit CUDA request waits instead (`as_gpu_busy`).
    """
    if selection.device != "cuda" or not is_cuda_out_of_memory(error) or _requested_device()[0] != "auto":
        return None
    return on_cpu(selection)


def on_cpu(selection: ASRSelection) -> ASRSelection:
    """The CPU selection under the same request and probe, for a job that must not use the GPU."""
    if selection.device != "cuda":
        return selection
    return select_asr_runtime(probe=replace(selection.probe, cuda_available=False))


#: How the speech stage runs a job that ended a media child out of GPU memory (`after_out_of_memory`).
UNBATCHED = "unbatched"
ON_CPU = "cpu"


def after_out_of_memory(exits: int, free_mib: int | None, held_mib: int | None = None) -> str | None:
    """How the speech stage runs a job that ended `exits` media children out of GPU memory; None before any.

    After the first, the batched stages run unbatched. After a second, automatic mode runs the job on the CPU,
    and an explicit CUDA device runs it unbatched again only once the GPU has more room than it had before the
    failed attempt loaded its model (`free_mib`); until then this raises `ASRJobNeedsRoom`, so the job waits. A
    job that would wait for more than the whole card raises `ASRExceedsGpu` and fails.
    `held_mib` is what the probe read before this process loaded the GPU model it already holds, if any.
    """
    if exits < 1:
        return None
    if exits < 2:
        return UNBATCHED
    device, _explicit = _requested_device()
    if device == "auto":
        return ON_CPU
    if device == "cuda":
        _admit_after_out_of_memory(free_mib, held_mib)
    return UNBATCHED


def waits_after_out_of_memory(exits: int) -> bool:
    """Whether a job that has now ended `exits` media children out of GPU memory waits for the GPU."""
    return exits >= 2 and _requested_device()[0] == "cuda"


def out_of_memory_wait(free_mib: int | None, now_mib: int | None = None) -> str:
    """The visible reason why a job that ran out of GPU memory waits, with the room it waits for."""
    if free_mib is None:
        return "the speech stage ran out of GPU memory twice; it waits for the GPU to admit it again"
    reason = (
        f"the speech stage ran out of GPU memory with {free_mib} MiB free before its model loaded; it runs again "
        f"when more than {free_mib + resource_status.min_free_vram_mb()} MiB are free"
    )
    return reason if now_mib is None else f"{reason}, and {now_mib} MiB are free now"


def _admit_after_out_of_memory(free_mib: int | None, held_mib: int | None) -> None:
    """Raise `ASRJobNeedsRoom` unless the probe reads more free GPU memory than `free_mib` plus the floor.

    The one setting `EVERMATTER_GPU_MIN_FREE_GB` (`resource_status.min_free_vram_mb`) is both the probe's
    admission floor and this retry margin: an operator who sets it to zero also lets the job retry as soon as
    the card has any more room than before. With `free_mib` unknown the probe's own admission decides.
    """
    # A model this process already loaded (a prewarm) holds memory that a fresh probe reads as taken, so the
    # reading from before that load is the one that compares with `free_mib`; a fresh probe would never admit.
    probe = probe_asr_runtime()
    now_mib = held_mib if held_mib is not None else probe.free_mib
    if free_mib is None or now_mib is None:
        return
    needed_mib = free_mib + resource_status.min_free_vram_mb()
    if now_mib > needed_mib:
        return
    if probe.total_mib is not None and needed_mib >= probe.total_mib:
        raise ASRExceedsGpu(
            f"the recording ran out of GPU memory twice with {free_mib} MiB free, and the GPU has {probe.total_mib} MiB "
            "in total"
        )
    raise ASRJobNeedsRoom(out_of_memory_wait(free_mib, now_mib))


def as_compute_runtime_error(error: BaseException) -> ASRComputeRuntimeError | None:
    if not is_compute_runtime_failure(error):
        return None
    return ASRComputeRuntimeError(f"ASR CUDA runtime failed: {type(error).__name__}: {error}")


def cuda_runtime_child_env(
    parent: dict[str, str] | None = None,
    *,
    roots: list[Path] | None = None,
    platform_name: str | None = None,
) -> dict[str, str]:
    """The media child's environment: its CUDA device list back, and CUDA-12 wheel directories first."""
    env = cuda_containment.give_devices_to_child(os.environ if parent is None else parent)
    platform_name = platform_name or sys.platform
    if platform_name not in {"linux", "win32"}:
        return env
    leaf = "bin" if platform_name == "win32" else "lib"
    roots = roots if roots is not None else _nvidia_roots()
    owned: list[str] = []
    for root in roots:
        for package in ("cublas", "cuda_runtime", "cudnn"):
            candidate = root / package / leaf
            if candidate.is_dir():
                owned.append(str(candidate))
    if not owned:
        return env
    key = "PATH" if platform_name == "win32" else "LD_LIBRARY_PATH"
    prior = env.get(key, "")
    env[key] = os.pathsep.join([*owned, *([prior] if prior else [])])
    return env


def other_environment_child_env() -> dict[str, str]:
    """The environment for a child that runs another Python environment, such as the diarizer sidecar.

    The media child's `cuda_runtime_child_env` puts this environment's CUDA libraries first on
    `LD_LIBRARY_PATH`, and on Windows the speech engine puts them first on `PATH` in process.
    The other environment ships its own CUDA and cuDNN build, which a library of this one would
    shadow. So each `PATH` and `LD_LIBRARY_PATH` entry inside this environment's package
    directories goes, whatever library it holds; every other entry stays.
    """
    env = dict(os.environ)
    owned = [_canonical(str(root)) for root in _own_package_roots()]
    for key in ("PATH", "LD_LIBRARY_PATH"):
        if key not in env:
            continue
        kept = [entry for entry in env[key].split(os.pathsep) if not _inside(entry, owned)]
        if any(kept):
            env[key] = os.pathsep.join(kept)
        else:
            del env[key]
    return env


def _own_package_roots() -> list[Path]:
    """The directories that this environment installs packages into, and wherever its CUDA wheels resolve from."""
    import sysconfig

    paths = sysconfig.get_paths()
    return [Path(paths["purelib"]), Path(paths["platlib"]), *_nvidia_roots()]


def _canonical(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(entry: str, roots: list[str]) -> bool:
    if not entry:
        return False  # an empty entry is the working directory, which is never this environment's own
    path = _canonical(entry)
    return any(path == root or path.startswith(root.rstrip(os.sep) + os.sep) for root in roots)


def _nvidia_roots() -> list[Path]:
    """Find namespace-package roots without importing native CUDA libraries."""
    import importlib.util

    spec = importlib.util.find_spec("nvidia")
    if spec is None or not spec.submodule_search_locations:
        return []
    return [Path(location) for location in spec.submodule_search_locations]

"""Private offline rollback for a managed Linux launcher. Called only by the protected refresh."""

from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def flush(directory: Path) -> None:
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def written(root: Path) -> Iterator[None]:
    """Put everything below `root` on disk once the block ends, with one call for its whole filesystem.

    An fsync for each of an installed launcher's many files would hold a refresh up on a busy disk, one journal
    commit at a time. `check_mounts` keeps other filesystems out of the tree. The descriptor is open before the first
    write, because syncfs reports the write errors that came after its open; Linux before 5.8 reports none.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield
        if libc.syncfs(fd):
            raise OSError(ctypes.get_errno(), "launcher filesystem sync failed")
    finally:
        os.close(fd)


def exchange(left: Path, right: Path) -> None:
    # Two renames could leave the launcher missing, including the interpreter that runs resume.
    libc = ctypes.CDLL(None, use_errno=True)
    at_fdcwd, rename_exchange = -100, 2
    if libc.renameat2(at_fdcwd, os.fsencode(left), at_fdcwd, os.fsencode(right), rename_exchange):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def check_layout(root: Path, runtime: Path, protected: list[Path]) -> None:
    require(root.is_absolute() and root.resolve(strict=True) == root, "expected a real launcher directory")
    config = root / "pyvenv.cfg"
    require(config.is_file(), "expected a launcher virtual environment")
    for line in config.read_text().splitlines():
        key, _, value = line.partition("=")
        if key.strip().lower() == "include-system-site-packages":
            require(value.strip().lower() == "false", "external system packages in the launcher")
    require(root.stat().st_dev == runtime.stat().st_dev, "launcher and runtime need the same filesystem")
    require(not any(p.resolve().is_relative_to(root) for p in [runtime, *protected]), "shared launcher directory")
    check_mounts(root)


def check_mounts(root: Path) -> None:
    # st_dev alone misses bind mounts of other directories on this volume.
    for entry in Path("/proc/self/mountinfo").read_bytes().splitlines():
        mount = entry.split()[4]
        for byte in (32, 9, 10, 92):
            mount = mount.replace(b"\\" + b"%03o" % byte, bytes([byte]))
        require(not Path(os.fsdecode(mount)).is_relative_to(root), "mount inside the launcher")


def entries(root: Path, missing: list[Path] | None = None):
    # With `missing`, a path that vanishes during the walk is collected there instead of raising.
    try:
        listing = os.scandir(root)
    except FileNotFoundError:
        if missing is None:
            raise
        missing.append(root)
        return
    with listing:
        for entry in sorted(listing, key=lambda e: e.name):
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                yield from entries(path, missing)
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                if missing is None:
                    raise
                missing.append(path)
                continue
            yield path, info


def capacity(root: Path, runtime: Path) -> tuple[int, int]:
    block = os.statvfs(runtime).f_frsize
    blocks, count = 1, 1
    for path, info in entries(root):
        require(stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode),
                "special file in the launcher")
        if path.name == "direct_url.json" and path.parent.name.endswith(".dist-info"):
            # PEP 660 import hooks can point outside the copy without changing sys.path.
            origin = json.loads(path.read_bytes())
            require(not origin.get("dir_info", {}).get("editable"), "editable package in the launcher")
        blocks += 1 + (info.st_size + block - 1) // block
        count += 1
    return blocks, count


def check_space(runtime: Path, size: tuple[int, int], copies: int) -> None:
    free = os.statvfs(runtime)
    blocks, count = size
    # Btrfs allocates inodes dynamically and reports zero for both the total and available counts.
    inodes_fit = free.f_files == 0 or free.f_favail >= count * copies
    require(free.f_bavail >= blocks * copies and inodes_fit,
            "insufficient space for launcher rollback and live writes")


def source_cache(path: Path) -> bool:
    if path.parent.name != "__pycache__":
        return False
    # CPython writes <cache>.<decimal id> before atomically replacing the cache.
    if path.suffix[1:].isdecimal():
        path = path.with_suffix("")
    if path.suffix != ".pyc":
        return False
    try:
        source = Path(importlib.util.source_from_cache(str(path)))
    except ValueError:
        return False
    return source.is_file() and not source.is_symlink()


def digest(root: Path, *, caches: list[Path] | None = None, missing: list[Path] | None = None) -> str:
    installed = hashlib.sha256(str(root.stat().st_mode).encode() + b"\0")
    generated = hashlib.sha256()
    interpreter = (root / "bin/python").resolve(strict=True)
    for path, info in entries(root, missing):
        relative = path.relative_to(root)
        # A failed start can populate source-backed caches. Sourceless bytecode is package content.
        cache = stat.S_ISREG(info.st_mode) and source_cache(path)
        result = generated if cache or (stat.S_ISDIR(info.st_mode) and path.name == "__pycache__") else installed
        record = [os.fsencode(relative) + b"\0" + str(info.st_mode).encode() + b"\0"]
        try:
            if stat.S_ISREG(info.st_mode):
                with path.open("rb") as stream:
                    record.append(hashlib.file_digest(stream, "sha256").digest())
            elif not stat.S_ISDIR(info.st_mode):
                require(stat.S_ISLNK(info.st_mode), "special file in the launcher")
                target = path.resolve(strict=True)
                require(target.is_relative_to(root) or (relative.parent == Path("bin") and target == interpreter),
                        "external package link in the launcher")
                record.append(os.fsencode(os.readlink(path)) + b"\0")
        except FileNotFoundError:
            if missing is None:
                raise
            missing.append(path)
            continue
        # The entry counts only once it was read whole, so a vanished file leaves no partial record.
        if cache and caches is not None:
            caches.append(path)
        for part in record:
            result.update(part)
    return installed.hexdigest() + "." + generated.hexdigest()


def installed_digest(root: Path) -> str:
    # A serving interpreter can replace or remove bytecode during the walk. Any other vanished file is a change.
    for _ in range(2):
        missing: list[Path] = []
        result = digest(root, missing=missing)
        if all(source_cache(path) for path in missing):
            return result.partition(".")[0]
    raise ValueError("launcher changed during the check")


def copy_identity(image: Path) -> str:
    # The launcher's own inode stays out: a copy abandoned before a launcher reinstall is still this owner's.
    return " ".join(str(p.lstat().st_ino) for p in (image.parent, image))


def reclaim_copies(root: Path, image: Path, protected: list[Path], template: str) -> None:
    # The shell's mktemp template names the scratch directories, so the pattern follows it.
    stem = template.rstrip("X")
    require(len(template) - len(stem) >= 3 and "/" not in template and not any(c in stem for c in "*?["),
            "expected a scratch name template")
    # The operator lock excludes other preparations. A matching name alone never proves ownership.
    for scratch in image.parent.parent.glob(stem + "?" * (len(template) - len(stem))):
        if scratch.is_symlink() or not scratch.is_dir() or scratch.stat().st_uid != os.getuid():
            continue
        marker, old = scratch / "copy-owner", scratch / image.name
        if marker.is_symlink() or not marker.is_file() or old.is_symlink() or not old.is_dir():
            continue
        # Markers from before the launcher inode was dropped carry it first; the copy's own inodes still match.
        if marker.read_text().split()[-2:] != copy_identity(old).split():
            continue
        directory = old.resolve(strict=True)
        require(not any(p.resolve().is_relative_to(directory) for p in [root, *protected]),
                "managed data inside an abandoned launcher copy")
        check_mounts(directory)
        shutil.rmtree(old)
        marker.unlink()


def snapshot(root: Path, image: Path) -> str:
    # A writable environment can have a read-only parent or share st_dev across bind mounts.
    with tempfile.TemporaryDirectory(dir=root.parent) as first, tempfile.TemporaryDirectory(dir=image.parent.parent) as second:
        exchange(Path(first), Path(second))
    size = capacity(root, image.parent)
    check_space(image.parent, size, 2)
    image.mkdir(mode=0o700)
    with (image.parent / "copy-owner").open("x") as marker:
        marker.write(copy_identity(image))
        marker.flush()
        os.fsync(marker.fileno())
    flush(image.parent)
    flush(image.parent.parent)
    with written(image):
        subprocess.run(["cp", "-aT", "--reflink=auto", "--", root, image], check=True)
        # A relative .pth entry can disappear when relocated. Python silently skips a missing path.
        for directory in (root, image):
            subprocess.run([directory / "bin/python", "-I", "-B", "-S", __file__, "imports"], check=True)
        check_space(image.parent, size, 1)
        original = digest(root)
        require(digest(image) == original, "launcher changed during the copy")
    flush(image.parent)
    # Device numbers can change across a reboot. Both names must still be on the same filesystem.
    return f"{root.stat().st_ino} {image.stat().st_ino} {original}"


def recover(root: Path, image: Path, proof: str, *, restore: bool, serving: bool = False) -> str:
    original, saved, expected = proof.split()
    require(original != saved and not image.is_symlink() and image.is_dir(), "missing private launcher copy")
    pair = str(root.stat().st_ino), str(image.stat().st_ino)
    if pair == (original, saved):
        require(digest(image) == expected, "damaged private launcher copy")
        if not restore:
            return "ready"
        exchange(root, image)
    else:
        require(pair == (saved, original), "launcher identity changed")
    flush(root.parent)
    flush(image.parent)
    caches: list[Path] = []
    actual = digest(root, caches=caches)
    if actual != expected:
        require(actual.partition(".")[0] == expected.partition(".")[0], "restored launcher differs from the saved copy")
        if serving:
            # A reboot can start the restored launcher before the script records the exchange.
            return "restored"
        # Never execute changed cache bytes. Only the stopped, verified source tree can rebuild them.
        for path in caches:
            path.unlink()
        for parent in {path.parent for path in caches}:
            flush(parent)
    return "restored"


def main() -> None:
    if sys.argv[1:] == ["imports"]:
        import site

        base = set(sys.path)
        finders, hooks = tuple(sys.meta_path), tuple(sys.path_hooks)
        site.main()
        root = Path(sys.prefix).resolve()
        for path in set(sys.path) - base:
            require(Path(path).resolve().is_relative_to(root), "external package path in the launcher")
        # Namespace packages can add import locations without changing the interpreter's search path.
        for name, module in list(sys.modules.items()):
            spec = getattr(module, "__spec__", None)
            for locations in (getattr(module, "__path__", None), getattr(spec, "submodule_search_locations", None)):
                for location in locations or ():
                    path = Path(location).resolve()
                    if path.is_relative_to(root):
                        continue
                    # A base site-packages directory is also below the standard library.
                    standard = name.partition(".")[0] in sys.stdlib_module_names
                    require(standard and any(path == Path(parent).joinpath(*name.split(".")).resolve() for parent in base),
                            "external package namespace in the launcher")
        # Only uv's virtualenv and setuptools' distutils shims have supported finder semantics.
        # An arbitrary lazy finder need not expose its external paths until the first import.
        require(tuple(sys.path_hooks) == hooks, "unsupported package path hook in the launcher")
        for finder in sys.meta_path:
            if finder not in finders:
                kind = type(finder)
                require((kind.__module__, kind.__name__) in {
                    ("_virtualenv", "_Finder"), ("_distutils_hack", "DistutilsMetaFinder"),
                }, "unsupported package finder in the launcher")
        return
    action, python, backup, record_name, reserve_name, *args = sys.argv[1:]
    root = Path(python).parents[1]
    image = Path(backup)
    record = image.parent / record_name
    if action == "clear":
        # A stray directory with the same name is never part of this transition.
        first, second, _ = args[0].split()
        require({str(root.lstat().st_ino), str(image.lstat().st_ino)} == {first, second},
                "unrecognized launcher copy")
        check_mounts(image.resolve(strict=True))
        shutil.rmtree(image)
        # A copy that a crash brings back half-deleted after its record is gone could never be retired.
        flush(image.parent)
        return
    if action == "match":
        # D4c: the copy may go only when the launcher's installed files match a digest its record keeps.
        sync = args[:1] == ["--sync"]
        proof, recorded, *protected = args[1:] if sync else args
        check_layout(root, image.parent, list(map(Path, protected)))
        with written(root) if sync else nullcontext():
            actual = installed_digest(root)
        print(actual)
        known = {proof.split()[2].partition(".")[0], *(item.partition(".")[0] for item in recorded.split())}
        sys.exit(0 if actual in known else 3)
    if action == "publish":
        runtime = Path(args[0])
        proof = args[1]
        require(recover(root, image, proof, restore=False) == "ready", "launcher changed before stop")
        require(digest(root) == proof.split()[2], "launcher changed before stop")
        with record.open("rb") as stream:
            os.fsync(stream.fileno())
        record.rename(runtime / record.name)
        image.rename(runtime / image.name)
        flush(image.parent)
        flush(runtime)
        return
    if action == "prepare":
        require(Path(python).parent == root / "bin", "expected the managed launcher in bin")
        template, *protected = args
        check_layout(root, image.parent, list(map(Path, protected)))
        for name in (image.name, reserve_name, record_name):
            destination = image.parent.parent / name
            require(not any(Path(p).resolve().is_relative_to(destination) for p in protected),
                    "managed data inside the reserved recovery paths")
        reclaim_copies(root, image, list(map(Path, protected)), template)
        print(snapshot(root, image))
    else:
        proof, *protected = args
        check_layout(root, image.parent, list(map(Path, protected)))
        print(recover(root, image, proof, restore=action == "restore", serving=action == "observe"))


if __name__ == "__main__":
    main()
